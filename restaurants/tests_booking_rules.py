"""Partner feedback: auto-confirm bookings up to a table limit, and require a valid UK mobile."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from core.tests.factories import make_diner, make_merchant, make_restaurant
from restaurants.booking_rules import normalise_uk_mobile
from restaurants.models import Booking

URL = "/user/api/restaurants/bookings"


class PhoneValidationTests(TestCase):
    def test_normalise(self):
        for raw in ("07123456789", "07123 456 789", "+44 7123 456789", "447123456789", "0044 7123 456789", "7123456789", "(07123) 456-789", "+44 (0)7123 456789", "44 07123 456789"):
            self.assertEqual(normalise_uk_mobile(raw), "07123 456789", raw)
        for raw in ("1234", "", "0712345678", "071234567890", "02071234567", "+1 7123456789", "abc07123456789", "+44 (0)20 7123 4567"):
            self.assertIsNone(normalise_uk_mobile(raw), raw)


class BookingRuleTests(TestCase):
    def setUp(self):
        _, merchant = make_merchant()
        self.restaurant = make_restaurant(merchant, total_tables=15, auto_confirm_table_limit=2)
        self.client = APIClient()
        self.diner = make_diner()
        self.client.force_authenticate(self.diner)
        self.when = (timezone.now() + timedelta(days=2)).replace(hour=19, minute=0, second=0, microsecond=0)

    def _book(self, phone="07123 456789", when=None):
        return self.client.post(URL, {
            "restaurant": self.restaurant.pk, "booking_date": (when or self.when).isoformat(),
            "number_of_guests": 2, "contact_name": "Sam", "contact_phone": phone,
        }, format="json")

    def test_invalid_phone_is_rejected(self):
        for phone in ("1234", ""):
            res = self._book(phone=phone)
            self.assertEqual(res.status_code, 400, phone)
            self.assertIn("contact_phone", res.data)
        self.assertFalse(Booking.objects.exists())

    def test_blank_phone_uses_valid_profile_number(self):
        self.diner.profile.phone_number = "+44 7700 900123"
        self.diner.profile.save()
        self.assertEqual(self._book(phone="").status_code, 201)
        self.assertEqual(Booking.objects.get().contact_phone, "07700 900123")

    def test_phone_is_stored_normalised(self):
        self.assertEqual(self._book(phone="+447123456789").status_code, 201)
        self.assertEqual(Booking.objects.get().contact_phone, "07123 456789")

    def test_auto_confirm_up_to_limit_then_pending(self):
        statuses = [self._book().data["status"] for _ in range(3)]
        self.assertEqual(statuses, ["confirmed", "confirmed", "pending"])
        self.assertEqual(list(Booking.objects.order_by("pk").values_list("auto_confirmed", flat=True)), [True, True, False])
        # A different time slot has its own auto-booking tables.
        self.assertEqual(self._book(when=self.when + timedelta(hours=3)).data["status"], "confirmed")

    def test_cancelled_auto_booking_frees_the_table(self):
        self._book()
        self._book()
        first = Booking.objects.filter(auto_confirmed=True).order_by("pk").first()
        first.status = Booking.STATUS_CANCELLED
        first.save()
        self.assertEqual(self._book().data["status"], "confirmed")

    def test_zero_limit_means_all_pending(self):
        self.restaurant.auto_confirm_table_limit = 0
        self.restaurant.save()
        self.assertEqual(self._book().data["status"], "pending")

    def test_limit_cannot_exceed_total_tables(self):
        from restaurants.serializers import RestaurantSerializer

        s = RestaurantSerializer(self.restaurant, data={"auto_confirm_table_limit": 16}, partial=True)
        self.assertFalse(s.is_valid())
        self.assertIn("auto_confirm_table_limit", s.errors)


class BookingEditTests(BookingRuleTests):
    def test_diner_moving_auto_booking_into_full_slot_goes_pending(self):
        self._book()
        self._book()
        later = self.when + timedelta(hours=4)
        moving = Booking.objects.order_by("pk").first()
        # Fill the later slot first.
        self._book(when=later)
        self._book(when=later)
        res = self.client.patch(f"{URL}/{moving.pk}", {"booking_date": later.isoformat()}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        moving.refresh_from_db()
        self.assertEqual((moving.status, moving.auto_confirmed), ("pending", False))

    def test_diner_moving_auto_booking_to_free_slot_stays_confirmed(self):
        self._book()
        moving = Booking.objects.get()
        later = self.when + timedelta(hours=4)
        res = self.client.patch(f"{URL}/{moving.pk}", {"booking_date": later.isoformat()}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        moving.refresh_from_db()
        self.assertEqual((moving.status, moving.auto_confirmed), ("confirmed", True))

    def test_edit_cannot_set_bad_phone(self):
        self._book()
        b = Booking.objects.get()
        res = self.client.patch(f"{URL}/{b.pk}", {"contact_phone": "1234"}, format="json")
        self.assertEqual(res.status_code, 400)
