"""Small fixture helpers shared by the email, agreement and booking tests."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone

from restaurants.models import City, Country, Deal, Restaurant
from users.models import UserProfile
from vouchers.models import Merchant

User = get_user_model()


def make_city(name="London"):
    country, _ = Country.objects.get_or_create(code="GB", defaults={"name": "United Kingdom"})
    city, _ = City.objects.get_or_create(slug=name.lower(), defaults={"name": name, "country": country})
    return city


def make_diner(email="diner@example.test", *, consented=False, legacy_opt_in=False, first_name="Sam"):
    user = User.objects.create_user(username=email.split("@")[0], email=email, password="pw-123456", first_name=first_name)
    profile, _ = UserProfile.objects.get_or_create(user=user, defaults={"role": UserProfile.ROLE_CUSTOMER})
    if consented:
        profile.marketing_opt_in = True
        profile.marketing_consent_at = timezone.now()
        profile.marketing_consent_source = "signup_checkbox"
    elif legacy_opt_in:
        profile.marketing_opt_in = True  # old default, no proof of consent
    profile.save()
    return user


def make_merchant(email="owner@example.test", first_name="Priya", last_name="Shah"):
    user = User.objects.create_user(
        username=email.split("@")[0], email=email, password="pw-123456",
        first_name=first_name, last_name=last_name, is_merchant=True, is_customer=False,
    )
    UserProfile.objects.get_or_create(user=user, defaults={"role": UserProfile.ROLE_MERCHANT})
    merchant, _ = Merchant.objects.get_or_create(user=user, defaults={"name": user.username})
    return user, merchant


def make_restaurant(merchant=None, *, name="Example Kitchen", days_old=30, verified=True, **kw):
    slug = kw.pop("slug", name.lower().replace(" ", "-"))
    defaults = dict(address="1 Example Road, Harrow", postcode="HA1 1AA", phone="07123 456789", email="")
    defaults.update(kw)
    restaurant = Restaurant.objects.create(
        merchant=merchant, name=name, slug=slug, city=make_city(), verified=verified, **defaults
    )
    if days_old:
        Restaurant.objects.filter(pk=restaurant.pk).update(created_at=timezone.now() - timedelta(days=days_old))
        restaurant.refresh_from_db()
    return restaurant


def make_deal(restaurant, *, live=True, **kw):
    now = timezone.now()
    defaults = dict(
        title="20% off", deal_type=Deal.DEAL_TYPE_PERCENTAGE, discount_percentage=20,
        start_date=now - timedelta(days=1), end_date=now + timedelta(days=30) if live else now - timedelta(days=20),
    )
    if not live:
        defaults["start_date"] = now - timedelta(days=40)
    defaults.update(kw)
    return Deal.objects.create(restaurant=restaurant, **defaults)
