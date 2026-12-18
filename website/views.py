"""Public, read-mostly API for the Discount Buddy marketing website.

All endpoints are anonymous (no JWT), CORS-enabled for the website's origins
(see CORS_* in settings) and rate limited. GET responses are cached briefly;
restaurant data comes live from the same tables the mobile apps use.
"""
from __future__ import annotations

import ipaddress
import logging
import math
import threading
from functools import wraps
from urllib.parse import quote
from xml.sax.saxutils import escape as xml_escape

from django.conf import settings
from django.core.cache import cache
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Max, Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from restaurants.models import Restaurant, RestaurantViewLog, Review
from restaurants.opening_hours import build_opening_status

from . import services
from .models import FAQ, SiteSettings
from .serializers import (
    ContactMessageSerializer,
    FAQSerializer,
    WaitlistSignupSerializer,
    WebPartnerRequestSerializer,
)

logger = logging.getLogger(__name__)

DEFAULT_TEAM_EMAIL = "info@markitupgroup.com"
BOT_MARKERS = ("bot", "crawl", "spider", "slurp", "preview", "headless", "lighthouse")


# --------------------------------------------------------------------------- #
# Plumbing
# --------------------------------------------------------------------------- #
class WebReadThrottle(AnonRateThrottle):
    scope = "web_read"


class WebFormThrottle(AnonRateThrottle):
    scope = "web_form"


class WebPartnerThrottle(AnonRateThrottle):
    scope = "partner_request"


class PublicAPIView(APIView):
    authentication_classes = []  # anonymous; ignore any stray Authorization header
    permission_classes = [AllowAny]
    throttle_classes = [WebReadThrottle]


def cached_get(seconds: int):
    """Cache a GET handler's JSON per host + path + query string."""

    def decorator(fn):
        @wraps(fn)
        def wrapper(self, request, *args, **kwargs):
            query = "&".join(f"{k}={v}" for k, v in sorted(request.query_params.items()))
            key = f"website:v1:{request.scheme}:{request.get_host()}:{request.path}?{query}"
            data = cache.get(key)
            if data is None:
                response = fn(self, request, *args, **kwargs)
                if response.status_code != 200:
                    return response
                data = response.data
                cache.set(key, data, seconds)
            response = Response(data)
            response["Cache-Control"] = f"public, max-age={seconds}"
            return response

        return wrapper

    return decorator


def _float(value):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _int(value, default, lo, hi):
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def _client_ip(request):
    ident = (WebReadThrottle().get_ident(request) or "").strip()
    try:
        return str(ipaddress.ip_address(ident))
    except ValueError:
        return None


def _notify_team(subject: str, body: str, recipient: str | None):
    """Email the team after the record is committed; never fail the request."""

    def _send():
        try:
            send_mail(
                subject=subject,
                message=body,
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[recipient or DEFAULT_TEAM_EMAIL],
                fail_silently=False,
            )
        except Exception:  # pragma: no cover - SMTP failures are logged, not surfaced
            logger.exception("Website notification email failed: %s", subject)

    # SMTP can take seconds; don't make the visitor wait for it.
    transaction.on_commit(lambda: threading.Thread(target=_send, daemon=True).start())


def _site_payload(site: SiteSettings) -> dict:
    # Founding places taken = restaurants flagged as Founding Partner on their current
    # partner agreement (capped at 50 in agreements.AgreementAcceptance).
    from agreements.models import AgreementAcceptance

    founding_taken = (
        AgreementAcceptance.objects.live()
        .filter(is_founding_partner=True)
        .values("restaurant_id")
        .distinct()
        .count()
    )
    socials = {
        "instagram": site.instagram_url,
        "tiktok": site.tiktok_url,
        "facebook": site.facebook_url,
        "linkedin": site.linkedin_url,
        "x": site.x_url,
    }
    return {
        "app_store_url": site.app_store_url,
        "play_store_url": site.play_store_url,
        "contact_email": site.contact_email,
        "partner_email": site.partner_email or site.contact_email,
        "socials": {k: v for k, v in socials.items() if v},
        "founding_partner": {
            "slots": site.founding_partner_slots,
            "taken": founding_taken,
            "remaining": max(0, site.founding_partner_slots - founding_taken),
        },
    }


# --------------------------------------------------------------------------- #
# Read endpoints
# --------------------------------------------------------------------------- #
class SiteView(PublicAPIView):
    """GET /api/web/v1/site — links, contact details, socials, founding-partner slots."""

    @cached_get(300)
    def get(self, request):
        return Response(_site_payload(SiteSettings.load()))


class HomeView(PublicAPIView):
    """GET /api/web/v1/home?city=<slug> — everything the home page needs in one call."""

    @cached_get(120)
    def get(self, request):
        now = timezone.now()
        cities = services.cities_payload(request)
        city_slug = request.query_params.get("city")
        city = next((c for c in cities if c["slug"] == city_slug), None)
        if city is None:
            city = next((c for c in cities if c["status"] == "live"), None)

        qs = services.live_restaurants(now)
        if city and city["status"] == "live":
            qs = qs.filter(city__slug=city["slug"])
        featured = list(
            qs.order_by("-is_featured", "-active_deals_count", "-claims_count", "-average_rating", "-created_at")[:6]
        )

        return Response(
            {
                "city": {"slug": city["slug"], "name": city["name"]} if city else None,
                "stats": services.stats_payload(now),
                "featured": [services.restaurant_card(r, request, now) for r in featured],
                "cities": cities,
                "testimonials": services.testimonials_payload(request),
                "loyalty_spotlight": services.loyalty_spotlight(request),
                "spin_wheel": services.spin_wheel_payload(request),
            }
        )


class StatsView(PublicAPIView):
    """GET /api/web/v1/stats — live platform counters."""

    @cached_get(300)
    def get(self, request):
        return Response(services.stats_payload())


class CityListView(PublicAPIView):
    """GET /api/web/v1/cities — active cities, live or coming soon."""

    @cached_get(300)
    def get(self, request):
        return Response(services.cities_payload(request))


class CuisineListView(PublicAPIView):
    """GET /api/web/v1/cuisines?city=<slug> — cuisines with live restaurant counts."""

    @cached_get(300)
    def get(self, request):
        city = request.query_params.get("city")
        return Response(services.cuisines_payload(None if city in (None, "", "all") else city))


class FAQListView(PublicAPIView):
    """GET /api/web/v1/faqs[?audience=diners|partners|account] — grouped FAQs."""

    @cached_get(300)
    def get(self, request):
        qs = FAQ.objects.filter(is_published=True)
        audience = request.query_params.get("audience")
        if audience:
            qs = qs.filter(audience=audience)
        grouped = {key: [] for key, _ in FAQ.AUDIENCE_CHOICES}
        for faq in qs:
            grouped[faq.audience].append(FAQSerializer(faq).data)
        if audience:
            grouped = {audience: grouped.get(audience, [])}
        return Response(
            {
                "groups": [
                    {"key": k, "label": label}
                    for k, label in FAQ.AUDIENCE_CHOICES
                    if k in grouped
                ],
                "faqs": grouped,
            }
        )


class SpinWheelView(PublicAPIView):
    """GET /api/web/v1/spin-wheel — prize slice labels of the active campaign (no odds/codes)."""

    @cached_get(300)
    def get(self, request):
        return Response({"campaign": services.spin_wheel_payload(request)})


class TestimonialListView(PublicAPIView):
    """GET /api/web/v1/testimonials — genuine 4-5★ in-app reviews."""

    @cached_get(300)
    def get(self, request):
        return Response(services.testimonials_payload(request, limit=_int(request.query_params.get("limit"), 12, 1, 30)))


class RestaurantListView(PublicAPIView):
    """
    GET /api/web/v1/restaurants

    Query params: city, cuisine, q, deal_type, ending_soon=1, has_deals=1,
    open_now=1, featured=1, slugs=a,b,c (favourites), lat, lng,
    sort=recommended|rating|newest|discount|distance, page, page_size (<=48).
    """

    SORTS = {
        "recommended": ("-active_deals_count", "-claims_count", "-average_rating", "-is_featured", "-created_at"),
        "rating": ("-average_rating", "-reviews_count", "-active_deals_count", "-created_at"),
        "newest": ("-created_at",),
    }

    @cached_get(60)
    def get(self, request):
        p = request.query_params
        now = timezone.now()
        qs = services.live_restaurants(now)

        city = p.get("city")
        if city and city != "all":
            qs = qs.filter(city__slug=city)
        cuisine = p.get("cuisine")
        if cuisine and cuisine != "all":
            qs = qs.filter(cuisines__slug=cuisine)

        live_deal = Q(deals__is_active=True, deals__start_date__lte=now, deals__end_date__gte=now)
        deal_type = p.get("deal_type")
        if deal_type:
            qs = qs.filter(live_deal, deals__deal_type=deal_type)
        if p.get("ending_soon") in ("1", "true"):
            qs = qs.filter(live_deal, deals__end_date__lte=now + services.ENDING_SOON_WINDOW)
        if p.get("has_deals") in ("1", "true"):
            qs = qs.filter(active_deals_count__gt=0)
        if p.get("featured") in ("1", "true"):
            qs = qs.filter(is_featured=True)

        slugs = [s for s in (p.get("slugs") or "").split(",") if s][:100]
        if "slugs" in p:
            qs = qs.filter(slug__in=slugs)

        q = (p.get("q") or "").strip()[:100]
        for term in q.split()[:5]:
            qs = qs.filter(
                Q(name__icontains=term)
                | Q(description__icontains=term)
                | Q(address__icontains=term)
                | Q(postcode__icontains=term)
                | Q(city__name__icontains=term)
                | Q(cuisines__name__icontains=term)
                | (live_deal & Q(deals__title__icontains=term))
            )
        qs = qs.distinct()

        lat, lng = _float(p.get("lat")), _float(p.get("lng"))
        if lat is not None and not -90 <= lat <= 90:
            lat = None
        if lng is not None and not -180 <= lng <= 180:
            lng = None
        sort = p.get("sort") or "recommended"
        if sort == "distance" and (lat is None or lng is None):
            sort = "recommended"
        open_now = p.get("open_now") in ("1", "true")

        page = _int(p.get("page"), 1, 1, 10_000)
        page_size = _int(p.get("page_size"), 12, 1, 48)

        if open_now or sort in ("discount", "distance"):
            items = list(qs.order_by(*self.SORTS["recommended"]))
            if open_now:
                items = [
                    r for r in items
                    if (build_opening_status(r.opening_slots.all(), now=now) or {}).get("is_open")
                ]
            if sort == "discount":
                items.sort(key=lambda r: -services.best_deal_value(r, now))
            elif sort == "distance":
                def by_distance(r):
                    d = services.restaurant_distance(r, lat, lng)
                    return float("inf") if d is None else d

                items.sort(key=by_distance)
            elif sort in self.SORTS and sort != "recommended":
                key = {
                    "rating": lambda r: (-(r.average_rating or 0), -(r.reviews_count or 0)),
                    "newest": lambda r: -r.created_at.timestamp(),
                }[sort]
                items.sort(key=key)
            count = len(items)
            page_items = items[(page - 1) * page_size: page * page_size]
        else:
            qs = qs.order_by(*self.SORTS.get(sort, self.SORTS["recommended"]))
            count = qs.count()
            page_items = list(qs[(page - 1) * page_size: page * page_size])

        return Response(
            {
                "count": count,
                "page": page,
                "page_size": page_size,
                "pages": max(1, math.ceil(count / page_size)),
                "sort": sort,
                "results": [services.restaurant_card(r, request, now, lat, lng) for r in page_items],
            }
        )


def _get_live_restaurant(identifier):
    qs = services.live_restaurants()
    restaurant = qs.filter(slug=identifier).first()
    if restaurant is None and str(identifier).isdigit():
        restaurant = qs.filter(pk=int(identifier)).first()
    return restaurant


class RestaurantDetailView(PublicAPIView):
    """GET /api/web/v1/restaurants/<slug> — full public profile, live deals, menu, hours, reviews."""

    def get(self, request, slug):
        restaurant = _get_live_restaurant(slug)
        if restaurant is None:
            return Response({"detail": "Restaurant not found."}, status=status.HTTP_404_NOT_FOUND)

        ua = (request.META.get("HTTP_USER_AGENT") or "").lower()
        if ua and not any(marker in ua for marker in BOT_MARKERS):
            try:
                RestaurantViewLog.objects.create(
                    restaurant=restaurant,
                    view_type=RestaurantViewLog.VIEW_TYPE_DETAIL,
                    ip_address=_client_ip(request),
                )
            except Exception:  # pragma: no cover - analytics must never break the page
                logger.exception("Failed to log website restaurant view")

        now = timezone.now()
        lat, lng = _float(request.query_params.get("lat")), _float(request.query_params.get("lng"))
        data = services.restaurant_detail(restaurant, request, now, lat, lng)
        data["similar"] = services.similar_restaurants(restaurant, request, now=now)
        response = Response(data)
        response["Cache-Control"] = "public, max-age=60"
        return response


class RestaurantReviewsView(PublicAPIView):
    """GET /api/web/v1/restaurants/<slug>/reviews?page= — paginated reviews."""

    @cached_get(120)
    def get(self, request, slug):
        restaurant = _get_live_restaurant(slug)
        if restaurant is None:
            return Response({"detail": "Restaurant not found."}, status=status.HTTP_404_NOT_FOUND)
        page = _int(request.query_params.get("page"), 1, 1, 10_000)
        page_size = _int(request.query_params.get("page_size"), 10, 1, 30)
        qs = Review.objects.filter(restaurant=restaurant).select_related("user", "user__profile").order_by("-created_at")
        count = qs.count()
        return Response(
            {
                "count": count,
                "page": page,
                "pages": max(1, math.ceil(count / page_size)),
                "results": [
                    services.review_payload(r, request)
                    for r in qs[(page - 1) * page_size: page * page_size]
                ],
            }
        )


# --------------------------------------------------------------------------- #
# Write endpoints (lead capture)
# --------------------------------------------------------------------------- #
class _FormView(PublicAPIView):
    serializer_class = None
    throttle_classes = [WebFormThrottle]

    def post(self, request):
        serializer = self.serializer_class(data=request.data, context={"request": request, "ip": _client_ip(request)})
        if serializer.is_spam():
            # Pretend success so bots learn nothing; store nothing.
            return Response({"detail": "Thanks!"}, status=status.HTTP_201_CREATED)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            instance = self.save(serializer, request)
        return Response(self.success_payload(instance), status=status.HTTP_201_CREATED)

    def save(self, serializer, request):
        return serializer.save()

    def success_payload(self, instance):
        return {"id": instance.id, "detail": "Thanks! We've received your message."}


class ContactView(_FormView):
    """POST /api/web/v1/contact {name, email, topic, message}"""

    serializer_class = ContactMessageSerializer

    def save(self, serializer, request):
        msg = serializer.save(
            ip_address=_client_ip(request),
            user_agent=(request.META.get("HTTP_USER_AGENT") or "")[:300],
        )
        site = SiteSettings.load()
        recipient = site.partner_email if msg.topic == msg.TOPIC_PARTNER and site.partner_email else site.contact_email
        _notify_team(
            subject=f"[Website] {msg.get_topic_display()} — {msg.name}",
            body=(
                f"New message from the Discount Buddy website.\n\n"
                f"Name:   {msg.name}\nEmail:  {msg.email}\nTopic:  {msg.get_topic_display()}\n\n"
                f"{msg.message}\n\nReceived: {timezone.localtime(msg.created_at):%Y-%m-%d %H:%M}\n"
                f"Reply directly to {msg.email}. Manage in Django admin → Website → Contact messages."
            ),
            recipient=recipient,
        )
        return msg

    def success_payload(self, instance):
        return {"id": instance.id, "detail": "Thanks! We'll get back to you within 1–2 working days."}


class WaitlistView(_FormView):
    """POST /api/web/v1/waitlist {email, city?, source?}"""

    serializer_class = WaitlistSignupSerializer

    def success_payload(self, instance):
        where = f" in {instance.city_name}" if instance.city_name else ""
        return {"id": instance.id, "detail": f"You're on the list! We'll email you when deals go live{where}."}


class PartnerRequestView(_FormView):
    """POST /api/web/v1/partner-requests — 'Become a partner' form."""

    serializer_class = WebPartnerRequestSerializer
    throttle_classes = [WebPartnerThrottle]

    def save(self, serializer, request):
        req = serializer.save()
        site = SiteSettings.load()
        _notify_team(
            subject=f"🔔 New Restaurant Partner Inquiry: {req.restaurant_name}",
            body=(
                "You have received a new 'Become a partner' enquiry from the Discount Buddy website.\n\n"
                f"Restaurant Name:    {req.restaurant_name}\n"
                f"Owner/Contact Name: {req.contact_name}\n"
                f"Email Address:      {req.email}\n"
                f"Phone Number:       {req.phone}\n"
                f"City Location:      {req.city_name}\n"
                f"Website:            {req.website or 'Not provided'}\n\n"
                f"ADDITIONAL COMMENTS:\n{req.comments or 'No comments provided.'}\n\n"
                f"Date Submitted: {timezone.localtime(req.created_at):%Y-%m-%d %H:%M}"
            ),
            recipient=site.partner_email or site.contact_email,
        )
        return req

    def success_payload(self, instance):
        return {
            "id": instance.id,
            "detail": "Thanks! Our partnership team will be in touch within 2 working days.",
        }


# --------------------------------------------------------------------------- #
# SEO: live sitemap of restaurant / city / cuisine landing pages
# --------------------------------------------------------------------------- #
class SitemapView(PublicAPIView):
    """
    GET /api/web/v1/sitemap.xml — every indexable dynamic page on the website.

    Referenced from the website's robots.txt (cross-host sitemap). Static pages
    are in the website's own /sitemap.xml.
    """

    throttle_classes = []  # crawlers fetch this; it is cached for an hour
    CACHE_KEY = "website:v1:sitemap"

    def get(self, request):
        xml = cache.get(self.CACHE_KEY)
        if xml is None:
            xml = self.build()
            cache.set(self.CACHE_KEY, xml, 3600)
        return HttpResponse(xml, content_type="application/xml; charset=utf-8")

    @staticmethod
    def build() -> str:
        base = getattr(settings, "WEBSITE_BASE_URL", "https://discountbuddyapp.co.uk").rstrip("/")
        restaurants = list(
            Restaurant.objects.filter(is_active=True, verified=True, city__is_active=True)
            .select_related("city")
            .prefetch_related("cuisines")
            .annotate(last_deal=Max("deals__updated_at"))
        )
        urls = {}  # loc -> (lastmod, priority)

        def add(loc, lastmod, priority):
            prev = urls.get(loc)
            if prev is None or (lastmod and (prev[0] is None or lastmod > prev[0])):
                urls[loc] = (lastmod, priority)

        for r in restaurants:
            lastmod = max(d for d in (r.updated_at, r.last_deal) if d)
            add(f"{base}/restaurant.html?slug={quote(r.slug)}", lastmod, "0.8")
            add(f"{base}/restaurants.html?city={quote(r.city.slug)}", lastmod, "0.9")
            for c in r.cuisines.all():
                if not c.is_active:
                    continue
                add(f"{base}/restaurants.html?city={quote(r.city.slug)}&cuisine={quote(c.slug)}", lastmod, "0.7")
                add(f"{base}/restaurants.html?cuisine={quote(c.slug)}", lastmod, "0.6")

        lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
        for loc in sorted(urls):
            lastmod, priority = urls[loc]
            lines.append(
                f"  <url><loc>{xml_escape(loc)}</loc>"
                + (f"<lastmod>{lastmod.date().isoformat()}</lastmod>" if lastmod else "")
                + f"<priority>{priority}</priority></url>"
            )
        lines.append("</urlset>")
        return "\n".join(lines) + "\n"
