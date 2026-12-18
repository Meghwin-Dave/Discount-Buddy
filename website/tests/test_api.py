"""Tests for the public website API (/api/web/v1/)."""
from datetime import time, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from restaurants.models import (
    City,
    Country,
    Cuisine,
    Deal,
    MenuCategory,
    MenuItem,
    OpeningSlot,
    Restaurant,
    RestaurantPartnerRequest,
    Review,
)
from website.models import FAQ, ContactMessage, SiteSettings, WaitlistSignup

User = get_user_model()
API = "/api/web/v1/"


def make_deal(restaurant, **kw):
    now = timezone.now()
    defaults = dict(
        title="Deal",
        deal_type=Deal.DEAL_TYPE_PERCENTAGE,
        discount_percentage=20,
        start_date=now - timedelta(days=1),
        end_date=now + timedelta(days=30),
    )
    defaults.update(kw)
    return Deal.objects.create(restaurant=restaurant, **defaults)


@override_settings(CORS_ALLOWED_ORIGINS=["https://www.example-site.test"])
class WebsiteAPITestBase(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient(HTTP_USER_AGENT="Mozilla/5.0")
        uk = Country.objects.create(name="United Kingdom", code="GB")
        self.london = City.objects.create(name="London", slug="london", country=uk, latitude=51.5, longitude=-0.12)
        self.leeds = City.objects.create(name="Leeds", slug="leeds", country=uk)
        self.pizza = Cuisine.objects.create(name="Pizza", slug="pizza", icon="🍕")
        self.sushi = Cuisine.objects.create(name="Sushi", slug="sushi", icon="🍣")

        self.r1 = Restaurant.objects.create(
            name="Napoli Slice", slug="napoli-slice", city=self.london, address="1 High St",
            postcode="E1 6AN", verified=True, latitude=51.52, longitude=-0.07, price_range=2,
        )
        self.r1.cuisines.add(self.pizza)
        self.r2 = Restaurant.objects.create(
            name="Hand Roll Bar", slug="hand-roll-bar", city=self.london, address="2 Soho Sq",
            postcode="W1D 3QA", verified=True, latitude=51.51, longitude=-0.13, is_featured=True,
            loyalty_card_enabled=True, loyalty_required_redemptions=5, loyalty_reward_description="Free handroll",
        )
        self.r2.cuisines.add(self.sushi)
        # Not public: unverified and inactive restaurants must never appear.
        Restaurant.objects.create(name="Hidden", slug="hidden", city=self.london, address="x", verified=False)
        Restaurant.objects.create(name="Gone", slug="gone", city=self.london, address="x", verified=True, is_active=False)

        make_deal(self.r1, title="2 for 1 pizza", deal_type=Deal.DEAL_TYPE_TWO_FOR_ONE, discount_percentage=None)
        make_deal(self.r2, title="10% off", discount_percentage=10)
        make_deal(self.r2, title="Expired", discount_percentage=40, end_date=timezone.now() - timedelta(days=1))

        for day in range(7):
            OpeningSlot.objects.create(restaurant=self.r1, day_of_week=day, opening_time=time(0, 0), closing_time=time(23, 59))

        cat = MenuCategory.objects.create(restaurant=self.r1, name="Pizzas")
        MenuItem.objects.create(category=cat, name="Margherita", price="9.50")
        MenuItem.objects.create(category=cat, name="Sold out", price="9.50", is_available=False)

        self.user = User.objects.create_user(
            email="jane@example.com", username="jane", password="pw-12345!", first_name="Jane", last_name="Smith"
        )
        Review.objects.create(user=self.user, restaurant=self.r1, rating=5, comment="Brilliant pizza and a great deal too!")


class ReadEndpointTests(WebsiteAPITestBase):
    def test_restaurant_list_only_public_and_live_deals(self):
        res = self.client.get(API + "restaurants")
        self.assertEqual(res.status_code, 200)
        slugs = [r["slug"] for r in res.data["results"]]
        self.assertCountEqual(slugs, ["napoli-slice", "hand-roll-bar"])
        r2 = next(r for r in res.data["results"] if r["slug"] == "hand-roll-bar")
        self.assertEqual([d["title"] for d in r2["deals"]], ["10% off"])  # expired deal excluded
        self.assertEqual(r2["deals"][0]["badge"], "10% OFF")
        r1 = next(r for r in res.data["results"] if r["slug"] == "napoli-slice")
        self.assertEqual(r1["deals"][0]["badge"], "2 FOR 1")
        self.assertEqual(r1["area"], "E1")
        self.assertEqual(r1["price_label"], "££")

    def test_filters(self):
        get = lambda q: [r["slug"] for r in self.client.get(API + "restaurants" + q).data["results"]]
        self.assertEqual(get("?cuisine=sushi"), ["hand-roll-bar"])
        self.assertEqual(get("?q=napoli"), ["napoli-slice"])
        self.assertEqual(get("?q=pizza"), ["napoli-slice"])  # cuisine/deal title match
        self.assertEqual(get("?city=leeds"), [])
        self.assertEqual(get("?open_now=1"), ["napoli-slice"])
        self.assertEqual(get("?deal_type=two_for_one"), ["napoli-slice"])
        self.assertEqual(get("?slugs=hand-roll-bar,hidden"), ["hand-roll-bar"])
        self.assertEqual(get("?slugs="), [])

    def test_sorts_and_pagination(self):
        res = self.client.get(API + "restaurants?sort=discount")
        self.assertEqual(res.data["results"][0]["slug"], "napoli-slice")  # 2-for-1 beats 10%
        res = self.client.get(API + "restaurants?sort=distance&lat=51.51&lng=-0.131")
        self.assertEqual(res.data["results"][0]["slug"], "hand-roll-bar")
        self.assertIsNotNone(res.data["results"][0]["distance_miles"])
        res = self.client.get(API + "restaurants?page_size=1&page=2")
        self.assertEqual((res.data["count"], res.data["pages"], len(res.data["results"])), (2, 2, 1))

    def test_detail(self):
        res = self.client.get(API + "restaurants/napoli-slice")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["menu"][0]["items"][0]["name"], "Margherita")
        self.assertEqual(len(res.data["menu"][0]["items"]), 1)
        self.assertEqual(len(res.data["weekly_hours"]), 7)
        self.assertEqual(res.data["reviews"][0]["name"], "Jane S.")
        self.assertNotIn("email", res.data["reviews"][0])
        self.assertEqual(res.data["similar"][0]["slug"], "hand-roll-bar")
        self.assertEqual(self.client.get(API + "restaurants/hidden").status_code, 404)
        self.assertEqual(self.client.get(API + "restaurants/missing").status_code, 404)

    def test_home_and_supporting_endpoints(self):
        home = self.client.get(API + "home").data
        self.assertEqual(home["city"]["slug"], "london")
        self.assertEqual(home["stats"]["restaurants"], 2)
        self.assertEqual(home["stats"]["active_deals"], 2)
        self.assertEqual(home["testimonials"][0]["name"], "Jane S.")
        self.assertEqual(home["loyalty_spotlight"]["name"], "Hand Roll Bar")
        statuses = {c["slug"]: c["status"] for c in home["cities"]}
        self.assertEqual(statuses, {"london": "live", "leeds": "coming_soon"})

        cuisines = {c["slug"]: c["restaurants_count"] for c in self.client.get(API + "cuisines").data}
        self.assertEqual(cuisines, {"pizza": 1, "sushi": 1})
        faqs = self.client.get(API + "faqs").data
        self.assertTrue(faqs["faqs"]["diners"])  # seeded by migration
        site = self.client.get(API + "site").data
        self.assertTrue(site["play_store_url"])
        # Founding places come from agreements flagged is_founding_partner (none here).
        self.assertEqual(site["founding_partner"]["remaining"], SiteSettings.load().founding_partner_slots)
        self.assertEqual(site["founding_partner"]["taken"], 0)
        self.assertEqual(self.client.get(API + "spin-wheel").data, {"campaign": None})

    def test_cors_only_on_website_api(self):
        origin = "https://www.example-site.test"
        res = self.client.get(API + "cities", HTTP_ORIGIN=origin)
        self.assertEqual(res["Access-Control-Allow-Origin"], origin)
        res = self.client.get("/user/api/restaurants/cities", HTTP_ORIGIN=origin)
        self.assertNotIn("Access-Control-Allow-Origin", res)
        res = self.client.get(API + "cities", HTTP_ORIGIN="https://evil.test")
        self.assertNotIn("Access-Control-Allow-Origin", res)

    def test_sitemap(self):
        res = self.client.get(API + "sitemap.xml")
        self.assertEqual(res.status_code, 200)
        self.assertIn("application/xml", res["Content-Type"])
        body = res.content.decode()
        self.assertIn("https://discountbuddyapp.co.uk/restaurant.html?slug=napoli-slice", body)
        self.assertIn("restaurants.html?city=london&amp;cuisine=pizza", body)
        self.assertNotIn("slug=hidden", body)
        self.assertNotIn("slug=gone", body)

    def test_ignores_bad_jwt(self):
        res = self.client.get(API + "cities", HTTP_AUTHORIZATION="Bearer not-a-token")
        self.assertEqual(res.status_code, 200)


@mock.patch("website.views.send_mail")
class FormEndpointTests(WebsiteAPITestBase):
    def test_contact(self, send_mail):
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(
                API + "contact",
                {"name": "Sam", "email": "sam@example.com", "topic": "support", "message": "The app won't load."},
                format="json",
            )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(ContactMessage.objects.get().topic, "support")
        bad = self.client.post(API + "contact", {"name": "", "email": "nope", "message": "hi"}, format="json")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(set(bad.data), {"name", "email", "message"})

    def test_honeypot_stores_nothing(self, send_mail):
        res = self.client.post(
            API + "contact",
            {"name": "Bot", "email": "b@example.com", "message": "buy stuff now", "company_website": "x"},
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        self.assertFalse(ContactMessage.objects.exists())

    def test_waitlist_is_idempotent(self, send_mail):
        for email in ("Fan@Example.com", "fan@example.com"):
            res = self.client.post(API + "waitlist", {"email": email, "city": "leeds"}, format="json")
            self.assertEqual(res.status_code, 201)
        signup = WaitlistSignup.objects.get()
        self.assertEqual((signup.email, signup.city, signup.city_name), ("fan@example.com", self.leeds, "Leeds"))

    def test_partner_request(self, send_mail):
        res = self.client.post(
            API + "partner-requests",
            {
                "restaurant_name": "New Place", "contact_name": "Ali", "email": "ali@example.com",
                "phone": "07700 900123", "city_name": "London", "website": "newplace.co.uk",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(RestaurantPartnerRequest.objects.get().website, "https://newplace.co.uk")
        bad = self.client.post(
            API + "partner-requests",
            {"restaurant_name": "X", "contact_name": "Y", "email": "y@example.com", "phone": "12", "city_name": "Z"},
            format="json",
        )
        self.assertEqual(bad.status_code, 400)
        self.assertIn("phone", bad.data)


class FAQAdminContentTests(TestCase):
    def test_unpublished_faqs_hidden(self):
        cache.clear()
        FAQ.objects.update(is_published=False)
        FAQ.objects.create(audience="account", question="Q?", answer="A.")
        data = APIClient().get(API + "faqs").data
        self.assertEqual([f["question"] for f in data["faqs"]["account"]], ["Q?"])
        self.assertEqual(data["faqs"]["diners"], [])
