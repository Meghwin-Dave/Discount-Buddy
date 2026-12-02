"""Read models for the public website API.

Everything here is derived live from the restaurants/configs apps; the website
API never returns hard-coded listings. Payloads are plain dicts so the shape is
explicit and stable for the static front end.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db.models import Avg, Count, Prefetch, Q
from django.utils import timezone

from core.services.image_service import ImageProcessingService
from restaurants.models import (
    City,
    Cuisine,
    Deal,
    DealUse,
    MenuCategory,
    MenuItem,
    Restaurant,
    RestaurantImage,
    Review,
)
from restaurants.opening_hours import build_opening_status, build_weekly_hours
from restaurants.services import calculate_distance, km_to_miles
from restaurants.views import annotate_restaurant_stats

ENDING_SOON_WINDOW = timedelta(hours=72)
NEW_RESTAURANT_WINDOW = timedelta(days=30)
CURRENCY = "£"


# --------------------------------------------------------------------------- #
# Small formatting helpers
# --------------------------------------------------------------------------- #
def absolute_url(url: str | None, request=None) -> str | None:
    """Make a media URL absolute so a site on another origin can load it."""
    if not url:
        return None
    if url.startswith(("http://", "https://", "//")):
        return url
    base = getattr(settings, "PUBLIC_MEDIA_BASE_URL", "")
    if base:
        return base.rstrip("/") + url
    return request.build_absolute_uri(url) if request is not None else url


def image_urls(instance, request=None) -> dict | None:
    """{medium, large} for a processed-image model, or None when it has no image."""
    if instance is None:
        return None
    medium = absolute_url(ImageProcessingService.get_resolved_url(instance, "medium"), request)
    large = absolute_url(ImageProcessingService.get_resolved_url(instance, "large"), request)
    if not (medium or large):
        return None
    return {"medium": medium or large, "large": large or medium}


def _money(value) -> str:
    value = Decimal(value)
    return f"{value:.0f}" if value == value.to_integral() else f"{value:.2f}"


def _number(value) -> str:
    value = float(value)
    return f"{value:.0f}" if value.is_integer() else f"{value:.1f}"


def price_label(price_range: int | None) -> str:
    return CURRENCY * max(1, min(4, int(price_range or 2)))


def postcode_district(postcode: str | None) -> str:
    """Outward code of a UK postcode ("E1 6AN" -> "E1"); empty when unknown."""
    if not postcode:
        return ""
    return postcode.strip().split()[0].upper()


def public_name(user) -> str:
    """First name + last initial. Never exposes an email or full surname."""
    first = (user.first_name or "").strip()
    last = (user.last_name or "").strip()
    if first:
        return f"{first} {last[0]}." if last else first
    return "Discount Buddy diner"


# --------------------------------------------------------------------------- #
# Deals
# --------------------------------------------------------------------------- #
def deal_is_live(deal: Deal, now=None) -> bool:
    now = now or timezone.now()
    return (
        deal.is_active
        and deal.start_date <= now <= deal.end_date
        and (deal.max_uses is None or deal.used_count < deal.max_uses)
    )


def deal_badge(deal: Deal) -> str:
    t = deal.deal_type
    if t == Deal.DEAL_TYPE_TWO_FOR_ONE:
        return "2 FOR 1"
    if t == Deal.DEAL_TYPE_PERCENTAGE and deal.discount_percentage:
        return f"{_number(deal.discount_percentage)}% OFF"
    if t == Deal.DEAL_TYPE_FIXED and deal.discount_amount:
        return f"{CURRENCY}{_money(deal.discount_amount)} OFF"
    if t == Deal.DEAL_TYPE_COMBO and deal.combo_price:
        return f"{CURRENCY}{_money(deal.combo_price)} COMBO"
    return (deal.short_description or "DEAL").upper()[:18]


def deal_value(deal: Deal) -> float:
    """Comparable 'how big is this deal' score used for the biggest-discount sort."""
    if deal.deal_type == Deal.DEAL_TYPE_TWO_FOR_ONE:
        return 50.0
    if deal.deal_type == Deal.DEAL_TYPE_PERCENTAGE and deal.discount_percentage:
        return float(deal.discount_percentage)
    if deal.deal_type == Deal.DEAL_TYPE_FIXED and deal.discount_amount:
        # Treat £ off against the minimum spend (or a typical £40 bill).
        spend = float(deal.minimum_spend or 40) or 40.0
        return min(100.0, float(deal.discount_amount) / spend * 100)
    return 5.0


def deal_payload(deal: Deal, request=None, now=None) -> dict:
    now = now or timezone.now()
    images = list(deal.images.all())  # prefetched by live_restaurants()
    image = next((i for i in images if i.is_primary), images[0] if images else None)
    return {
        "id": deal.id,
        "title": deal.title,
        "description": deal.description,
        "short_description": deal.short_description or "",
        "type": deal.deal_type,
        "type_label": deal.get_deal_type_display(),
        "badge": deal_badge(deal),
        "discount_percentage": deal.discount_percentage,
        "discount_amount": str(deal.discount_amount) if deal.discount_amount is not None else None,
        "combo_price": str(deal.combo_price) if deal.combo_price is not None else None,
        "minimum_spend": str(deal.minimum_spend) if deal.minimum_spend is not None else None,
        "terms": deal.terms_and_conditions,
        "starts_at": deal.start_date.isoformat(),
        "ends_at": deal.end_date.isoformat(),
        "ending_soon": deal.end_date - now <= ENDING_SOON_WINDOW,
        "is_featured": deal.is_featured,
        "max_per_user": deal.max_per_user,
        "image": image_urls(image, request),
    }


# --------------------------------------------------------------------------- #
# Restaurants
# --------------------------------------------------------------------------- #
def _gallery_prefetch():
    return Prefetch(
        "images",
        queryset=RestaurantImage.objects.filter(image_type=RestaurantImage.TYPE_GALLERY).order_by(
            "-is_primary", "order", "id"
        ),
        to_attr="gallery_images",
    )


def _deals_prefetch(now):
    return Prefetch(
        "deals",
        queryset=Deal.objects.filter(is_active=True, start_date__lte=now, end_date__gte=now)
        .order_by("-is_featured", "-created_at")
        .prefetch_related("images"),
        to_attr="live_deals",
    )


def live_restaurants(now=None):
    """Restaurants that are visible to the public: active, verified, in an active city."""
    now = now or timezone.now()
    qs = (
        Restaurant.objects.filter(is_active=True, verified=True, city__is_active=True)
        .select_related("city", "city__country")
        .prefetch_related("cuisines", "opening_slots", _gallery_prefetch(), _deals_prefetch(now))
    )
    return annotate_restaurant_stats(qs)


def _live_deals(restaurant, now) -> list:
    deals = getattr(restaurant, "live_deals", None)
    if deals is None:
        deals = list(restaurant.deals.filter(is_active=True, start_date__lte=now, end_date__gte=now))
    return [d for d in deals if deal_is_live(d, now)]


def best_deal_value(restaurant, now=None) -> float:
    deals = _live_deals(restaurant, now or timezone.now())
    return max((deal_value(d) for d in deals), default=0.0)


def restaurant_cover(restaurant, request=None) -> dict | None:
    images = getattr(restaurant, "gallery_images", None)
    if images is None:
        images = list(
            restaurant.images.filter(image_type=RestaurantImage.TYPE_GALLERY).order_by("-is_primary", "order", "id")
        )
    for img in images:
        urls = image_urls(img, request)
        if urls:
            return urls
    return None


def restaurant_distance(restaurant, lat, lng) -> float | None:
    if lat is None or lng is None or restaurant.latitude is None or restaurant.longitude is None:
        return None
    km = calculate_distance(lat, lng, restaurant.latitude, restaurant.longitude)
    return round(km_to_miles(km), 1) if km is not None else None


def restaurant_card(restaurant, request=None, now=None, lat=None, lng=None) -> dict:
    now = now or timezone.now()
    deals = _live_deals(restaurant, now)
    status = build_opening_status(restaurant.opening_slots.all(), now=now)
    rating = float(getattr(restaurant, "average_rating", 0) or 0)
    return {
        "id": restaurant.id,
        "slug": restaurant.slug,
        "name": restaurant.name,
        "city": {"slug": restaurant.city.slug, "name": restaurant.city.name},
        "area": postcode_district(restaurant.postcode),
        "cuisines": [{"slug": c.slug, "name": c.name, "icon": c.icon} for c in restaurant.cuisines.all()],
        "price_range": restaurant.price_range,
        "price_label": price_label(restaurant.price_range),
        "rating": round(rating, 1),
        "reviews_count": int(getattr(restaurant, "reviews_count", 0) or 0),
        "image": restaurant_cover(restaurant, request),
        "is_new": restaurant.created_at >= now - NEW_RESTAURANT_WINDOW,
        "is_featured": restaurant.is_featured,
        "deals_count": len(deals),
        "deals": [deal_payload(d, request, now) for d in deals[:3]],
        "has_ending_soon": any(d.end_date - now <= ENDING_SOON_WINDOW for d in deals),
        "opening_status": status,
        "loyalty_card_enabled": restaurant.loyalty_card_enabled,
        "bookings_enabled": restaurant.bookings_enabled,
        "latitude": restaurant.latitude,
        "longitude": restaurant.longitude,
        "distance_miles": restaurant_distance(restaurant, lat, lng),
    }


def review_payload(review: Review, request=None) -> dict:
    avatar = None
    profile = getattr(review.user, "profile", None)
    if profile is not None:
        avatar = absolute_url(ImageProcessingService.get_resolved_url(profile, "medium"), request)
    return {
        "id": review.id,
        "name": public_name(review.user),
        "is_anonymous": not (review.user.first_name or "").strip(),
        "avatar": avatar,
        "rating": review.rating,
        "comment": review.comment,
        "is_verified": review.is_verified,
        "created_at": review.created_at.isoformat(),
    }


def restaurant_detail(restaurant, request=None, now=None, lat=None, lng=None) -> dict:
    now = now or timezone.now()
    data = restaurant_card(restaurant, request, now, lat, lng)
    deals = _live_deals(restaurant, now)
    data["deals"] = [deal_payload(d, request, now) for d in deals]

    gallery = []
    for img in getattr(restaurant, "gallery_images", []):
        urls = image_urls(img, request)
        if urls:
            gallery.append({**urls, "alt": img.alt_text or restaurant.name})

    menu = []
    menu_images = []
    if restaurant.menu_type == Restaurant.MENU_TYPE_IMAGE:
        for img in RestaurantImage.objects.filter(restaurant=restaurant, image_type=RestaurantImage.TYPE_MENU).order_by(
            "order", "id"
        ):
            urls = image_urls(img, request)
            if urls:
                menu_images.append(urls)
    else:
        categories = (
            MenuCategory.objects.filter(restaurant=restaurant, is_active=True)
            .order_by("order", "id")
            .prefetch_related(
                Prefetch("items", queryset=MenuItem.objects.filter(is_available=True).order_by("order", "id"))
            )
        )
        for cat in categories:
            items = [
                {
                    "name": item.name,
                    "description": item.description,
                    "price": str(item.price),
                    "is_vegetarian": item.is_vegetarian,
                    "is_vegan": item.is_vegan,
                    "is_gluten_free": item.is_gluten_free,
                    "image": image_urls(item, request),
                }
                for item in cat.items.all()
            ]
            if items:
                menu.append({"name": cat.name, "description": cat.description, "items": items})

    reviews = (
        Review.objects.filter(restaurant=restaurant)
        .select_related("user", "user__profile")
        .order_by("-created_at")[:6]
    )
    distribution = dict(
        Review.objects.filter(restaurant=restaurant).order_by().values_list("rating").annotate(n=Count("id"))
    )

    data.update(
        {
            "description": restaurant.description,
            "address": restaurant.address,
            "postcode": restaurant.postcode,
            "phone": restaurant.phone,
            "website": restaurant.website,
            "facilities": [
                {"slug": f.slug, "name": f.name, "icon": f.icon} for f in restaurant.facilities.filter(is_active=True)
            ],
            "gallery": gallery,
            "menu_type": restaurant.menu_type,
            "menu": menu,
            "menu_images": menu_images,
            "weekly_hours": build_weekly_hours(restaurant.opening_slots.all(), now=now),
            "occupancy": restaurant.occupancy,
            "occupancy_label": restaurant.get_occupancy_display(),
            "loyalty": (
                {
                    "required_visits": restaurant.loyalty_required_redemptions,
                    "reward": restaurant.loyalty_reward_description,
                }
                if restaurant.loyalty_card_enabled
                else None
            ),
            "reviews": [review_payload(r, request) for r in reviews],
            "rating_distribution": {str(i): distribution.get(i, 0) for i in range(5, 0, -1)},
            "directions_url": (
                f"https://www.google.com/maps/search/?api=1&query={restaurant.latitude},{restaurant.longitude}"
                if restaurant.latitude is not None and restaurant.longitude is not None
                else None
            ),
        }
    )
    return data


def similar_restaurants(restaurant, request=None, limit=3, now=None) -> list[dict]:
    now = now or timezone.now()
    cuisine_ids = list(restaurant.cuisines.values_list("id", flat=True))
    qs = live_restaurants(now).filter(city=restaurant.city).exclude(pk=restaurant.pk)
    same = list(qs.filter(cuisines__in=cuisine_ids).distinct()[:limit]) if cuisine_ids else []
    if len(same) < limit:
        same += list(qs.exclude(pk__in=[r.pk for r in same]).order_by("-active_deals_count", "-average_rating")[: limit - len(same)])
    return [restaurant_card(r, request, now) for r in same]


# --------------------------------------------------------------------------- #
# Cities, cuisines, stats, testimonials
# --------------------------------------------------------------------------- #
LIVE_RESTAURANT_Q = Q(restaurants__is_active=True, restaurants__verified=True)


def cities_payload(request=None) -> list[dict]:
    cities = (
        City.objects.filter(is_active=True)
        .select_related("country")
        .annotate(live_count=Count("restaurants", filter=LIVE_RESTAURANT_Q, distinct=True))
        .order_by("-live_count", "name")
    )
    # One cover image per live city: the top featured/most-reviewed restaurant's primary photo.
    covers = {}
    live_ids = [c.id for c in cities if c.live_count]
    if live_ids:
        imgs = (
            RestaurantImage.objects.filter(
                image_type=RestaurantImage.TYPE_GALLERY,
                restaurant__city_id__in=live_ids,
                restaurant__is_active=True,
                restaurant__verified=True,
            )
            .select_related("restaurant")
            .order_by("-restaurant__is_featured", "-is_primary", "order", "id")
        )
        for img in imgs:
            cid = img.restaurant.city_id
            if cid not in covers:
                urls = image_urls(img, request)
                if urls:
                    covers[cid] = urls
    return [
        {
            "slug": c.slug,
            "name": c.name,
            "country": c.country.name if c.country_id else "",
            "country_code": c.country.code if c.country_id else "",
            "status": "live" if c.live_count else "coming_soon",
            "restaurants_count": c.live_count,
            "image": covers.get(c.id),
            "latitude": c.latitude,
            "longitude": c.longitude,
        }
        for c in cities
    ]


def cuisines_payload(city_slug: str | None = None) -> list[dict]:
    flt = Q(restaurants__is_active=True, restaurants__verified=True, restaurants__city__is_active=True)
    if city_slug:
        flt &= Q(restaurants__city__slug=city_slug)
    cuisines = (
        Cuisine.objects.filter(is_active=True)
        .annotate(live_count=Count("restaurants", filter=flt, distinct=True))
        .order_by("-live_count", "name")
    )
    return [{"slug": c.slug, "name": c.name, "icon": c.icon, "restaurants_count": c.live_count} for c in cuisines]


def stats_payload(now=None) -> dict:
    now = now or timezone.now()
    live = Restaurant.objects.filter(is_active=True, verified=True, city__is_active=True)
    review_agg = Review.objects.filter(restaurant__in=live).aggregate(avg=Avg("rating"), n=Count("id"))
    redeemed = DealUse.objects.filter(is_redeemed=True)
    return {
        "restaurants": live.count(),
        "cities": City.objects.filter(is_active=True, restaurants__in=live).distinct().count(),
        "active_deals": Deal.objects.filter(
            restaurant__in=live, is_active=True, start_date__lte=now, end_date__gte=now
        ).count(),
        "redemptions": redeemed.count(),
        "diners": redeemed.values("user").distinct().count(),
        "reviews": review_agg["n"] or 0,
        "average_rating": round(float(review_agg["avg"] or 0), 1),
    }


def testimonials_payload(request=None, limit=12) -> list[dict]:
    """Genuine 4-5 star in-app reviews with a written comment."""
    reviews = (
        Review.objects.filter(
            rating__gte=4,
            restaurant__is_active=True,
            restaurant__verified=True,
        )
        .exclude(comment__isnull=True)
        .exclude(comment__regex=r"^\s*$")
        .select_related("user", "user__profile", "restaurant", "restaurant__city")
        .order_by("-is_verified", "-created_at")[: limit * 3]
    )
    out = []
    for r in reviews:
        if len(r.comment.strip()) < 20:
            continue
        item = review_payload(r, request)
        item["restaurant"] = {"slug": r.restaurant.slug, "name": r.restaurant.name}
        item["city"] = r.restaurant.city.name
        out.append(item)
        if len(out) >= limit:
            break
    return out


def loyalty_spotlight(request=None) -> dict | None:
    r = (
        Restaurant.objects.filter(
            is_active=True,
            verified=True,
            city__is_active=True,
            loyalty_card_enabled=True,
            loyalty_required_redemptions__isnull=False,
        )
        .select_related("city")
        .order_by("-is_featured", "-created_at")
        .first()
    )
    if not r:
        return None
    return {
        "slug": r.slug,
        "name": r.name,
        "city": r.city.name,
        "required_visits": r.loyalty_required_redemptions,
        "reward": r.loyalty_reward_description,
    }


def spin_wheel_payload(request=None) -> dict | None:
    from configs.models import SpinToWinCampaign

    campaign = SpinToWinCampaign.objects.filter(is_active=True).order_by("-created_at").first()
    if not campaign:
        return None
    items = [
        {
            "title": item.title,
            "icon": item.icon,
            "is_prize": item.item_type != item.ITEM_EMPTY,
            "image": absolute_url(item.image.url, request) if item.image else None,
        }
        for item in campaign.items.filter(is_active=True).order_by("slice_index", "id")
    ]
    if len(items) < 2:
        return None
    return {"title": campaign.title, "description": campaign.description, "items": items}
