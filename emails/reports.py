"""Content for the automatic emails, built only from real data."""
from datetime import datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone

from .services import live_deal_q

NO_DEAL_REMINDER_MAX = 4
NO_DEAL_REMINDER_GAP_DAYS = 7
DIGEST_MAX_DEALS = 6


def london_now():
    return timezone.localtime()  # TIME_ZONE = Europe/London


def week_start(dt=None):
    """Monday 00:00 (Europe/London) of the week containing dt, as an aware datetime."""
    local = timezone.localtime(dt) if dt else london_now()
    monday = (local - timedelta(days=local.weekday())).date()
    return timezone.make_aware(datetime.combine(monday, time.min))


def previous_week_range(now=None):
    """(start, end) of last Monday 00:00 -> this Monday 00:00, Europe/London."""
    end = week_start(now)
    start = week_start(end - timedelta(days=1))
    return start, end


# --------------------------------------------------------------------------- diner digest
def digest_content(now=None):
    """New restaurants from the last 7 days plus up to 6 live deals. Empty -> send nothing."""
    from restaurants.models import Deal, Restaurant

    now = now or timezone.now()
    new_restaurants = list(
        Restaurant.objects.filter(is_active=True, verified=True, created_at__gte=now - timedelta(days=7))
        .select_related("city")
        .order_by("-created_at")[:12]
    )
    live_deals = list(
        Deal.objects.filter(live_deal_q(now), restaurant__is_active=True, restaurant__verified=True)
        .select_related("restaurant", "restaurant__city")
        .order_by("-is_featured", "-created_at")[:DIGEST_MAX_DEALS]
    )
    return {"new_restaurants": new_restaurants, "live_deals": live_deals}


# --------------------------------------------------------------------------- owner reminders
def reminders_since_last_deal(restaurant):
    """No-deal reminders sent since the restaurant last created a deal."""
    from .models import EmailLog

    last_deal = restaurant.deals.order_by("-created_at").values_list("created_at", flat=True).first()
    qs = EmailLog.objects.filter(
        restaurant=restaurant,
        email_type=EmailLog.TYPE_NO_DEAL_REMINDER,
        status__in=EmailLog.DELIVERED_STATUSES,
    )
    if last_deal:
        qs = qs.filter(created_at__gt=last_deal)
    return qs.count()


# --------------------------------------------------------------------------- owner weekly report
def owner_report(restaurant, start, end):
    """Numbers for one restaurant for [start, end). Only what the database really stores."""
    from restaurants.models import Booking, DealClickLog, DealUse, RestaurantViewLog

    at_restaurant = Q(restaurant=restaurant) | Q(restaurant__isnull=True, deal__restaurant=restaurant)
    week_uses = DealUse.objects.filter(at_restaurant, is_redeemed=True, redeemed_at__gte=start, redeemed_at__lt=end)
    redemptions = week_uses.count()

    diners = set(week_uses.values_list("user_id", flat=True))
    returning_ids = set(
        DealUse.objects.filter(at_restaurant, is_redeemed=True, redeemed_at__lt=start, user_id__in=diners)
        .values_list("user_id", flat=True)
        .distinct()
    )
    returning = len(returning_ids)
    new = len(diners) - returning

    bookings = Booking.objects.filter(restaurant=restaurant, created_at__gte=start, created_at__lt=end).count()
    profile_views = RestaurantViewLog.objects.filter(
        restaurant=restaurant, view_type=RestaurantViewLog.VIEW_TYPE_DETAIL, created_at__gte=start, created_at__lt=end
    ).count()
    deal_views = DealClickLog.objects.filter(restaurant=restaurant, created_at__gte=start, created_at__lt=end).count()

    live_deals = list(restaurant.deals.filter(live_deal_q()).order_by("end_date"))

    totals = (redemptions, new, returning, bookings, profile_views, deal_views)
    return {
        "redemptions": redemptions,
        "new_diners": new,
        "returning_diners": returning,
        "bookings": bookings,
        "profile_views": profile_views,
        "deal_views": deal_views,
        "live_deals": live_deals,
        "all_zero": not any(totals),
        "week_start": timezone.localtime(start).date(),
        "week_end": (timezone.localtime(end) - timedelta(days=1)).date(),
    }
