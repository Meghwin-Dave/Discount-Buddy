"""
Booking rules requested by partner restaurants:

1. Contact phone must be a real UK mobile number so the restaurant can call a
   diner who hasn't arrived. A UK mobile is 10 digits after the leading 0 / +44
   (07xxx xxxxxx). Stored normalised as 07xxx xxxxxx.
2. Auto-confirm up to a limit: a restaurant with e.g. 15 tables can let 4 be
   booked automatically. While fewer than `auto_confirm_table_limit`
   auto-confirmed bookings overlap the requested time, a new booking is
   confirmed instantly; beyond that it waits for the restaurant to accept.
"""
import re
from datetime import timedelta

from django.conf import settings

PHONE_ERROR = "Enter a valid 10-digit UK mobile number, e.g. 07123 456789."
_UK_MOBILE_RE = re.compile(r"^7\d{9}$")


def normalise_uk_mobile(raw: str) -> str | None:
    """Return '07xxx xxxxxx' for a valid UK mobile, else None."""
    digits = re.sub(r"[\s\-().]", "", raw or "")
    if digits.startswith("+"):
        digits = digits[1:]
        if not digits.startswith("44"):
            return None
    if not digits.isdigit():
        return None
    if digits.startswith("0044"):
        digits = digits[4:]
    elif digits.startswith("44") and len(digits) in (12, 13):
        digits = digits[2:]
    if digits.startswith("0"):  # national 07..., or the "+44 (0)7..." style
        digits = digits[1:]
    if not _UK_MOBILE_RE.match(digits):
        return None
    national = "0" + digits
    return f"{national[:5]} {national[5:]}"


def turn_window():
    return timedelta(minutes=settings.BOOKING_TABLE_TURN_MINUTES)


def overlapping_auto_confirmed(restaurant, booking_date, exclude_pk=None):
    """Auto-confirmed bookings still holding a table around booking_date."""
    from .models import Booking

    window = turn_window()
    qs = Booking.objects.filter(
        restaurant=restaurant,
        auto_confirmed=True,
        status__in=[Booking.STATUS_CONFIRMED, Booking.STATUS_ARRIVED],
        booking_date__gt=booking_date - window,
        booking_date__lt=booking_date + window,
    )
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    return qs


def can_auto_confirm(restaurant, booking_date, exclude_pk=None) -> bool:
    limit = restaurant.auto_confirm_table_limit or 0
    if limit <= 0:
        return False
    return overlapping_auto_confirmed(restaurant, booking_date, exclude_pk=exclude_pk).count() < limit
