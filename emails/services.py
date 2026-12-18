"""
Sending email: one place that applies the rules from the email spec.

* Never send to an address in EmailSuppression (scope-aware).
* Every marketing / owner-service email carries a signed one-click unsubscribe
  link plus List-Unsubscribe and List-Unsubscribe-Post headers.
* Every send (or skip) is written to EmailLog.
"""
import logging
from dataclasses import dataclass, field

from django.conf import settings
from django.core import signing
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from .models import EmailLog, EmailSuppression

logger = logging.getLogger(__name__)

UNSUBSCRIBE_SALT = "emails.unsubscribe"

# Which suppression scope each kind of email respects. None = transactional
# (OTP, signed contract): only a hard "all" suppression (bounce/complaint) blocks it.
CATEGORY_MARKETING = EmailSuppression.SCOPE_MARKETING
CATEGORY_OWNER_SERVICE = EmailSuppression.SCOPE_OWNER_SERVICE
CATEGORY_TRANSACTIONAL = None


# --------------------------------------------------------------------------- tokens
def make_unsubscribe_token(email: str, scope: str) -> str:
    return signing.dumps({"e": email.strip().lower(), "s": scope}, salt=UNSUBSCRIBE_SALT, compress=True)


def read_unsubscribe_token(token: str):
    """Return (email, scope) or raise signing.BadSignature. Tokens do not expire."""
    data = signing.loads(token, salt=UNSUBSCRIBE_SALT)
    email, scope = data.get("e"), data.get("s")
    if not email or scope not in dict(EmailSuppression.SCOPE_CHOICES):
        raise signing.BadSignature("Malformed unsubscribe token")
    return email, scope


def unsubscribe_url(email: str, scope: str) -> str:
    path = reverse("emails:unsubscribe", kwargs={"token": make_unsubscribe_token(email, scope)})
    return f"{settings.BACKEND_PUBLIC_URL}{path}"


# --------------------------------------------------------------------------- helpers
def first_name_for(user) -> str:
    name = (getattr(user, "first_name", "") or "").strip()
    return name or "there"


def owner_email_for(restaurant) -> str:
    """Owner address: restaurant.email, falling back to the merchant account's email."""
    if restaurant.email:
        return restaurant.email.strip()
    merchant = getattr(restaurant, "merchant", None)
    user = getattr(merchant, "user", None) if merchant else None
    return (user.email or "").strip() if user else ""


def owner_user_for(restaurant):
    merchant = getattr(restaurant, "merchant", None)
    return getattr(merchant, "user", None) if merchant else None


def already_sent(email_type: str, *, since, user=None, restaurant=None, to_email=None) -> bool:
    """Idempotency: has this email type gone to this person/restaurant since `since`?"""
    qs = EmailLog.objects.filter(
        email_type=email_type, created_at__gte=since, status__in=EmailLog.DELIVERED_STATUSES
    )
    if user is not None:
        qs = qs.filter(user=user)
    if restaurant is not None:
        qs = qs.filter(restaurant=restaurant)
    if to_email is not None:
        qs = qs.filter(to_email__iexact=to_email)
    return qs.exists()


def base_context() -> dict:
    return {
        "company_name": settings.COMPANY_LEGAL_NAME,
        "company_number": settings.COMPANY_NUMBER,
        "company_address": settings.COMPANY_POSTAL_ADDRESS,
        "contact_email": settings.EMAIL_CONTACT_ADDRESS,
        "logo_url": settings.EMAIL_LOGO_URL,
        "app_url": settings.APP_DOWNLOAD_URL,
        "merchant_app_url": settings.MERCHANT_APP_URL,
        "support_whatsapp": settings.SUPPORT_WHATSAPP,
        "year": timezone.localtime().year,
    }


# --------------------------------------------------------------------------- send
@dataclass
class OutgoingEmail:
    to_email: str
    email_type: str
    subject: str
    template: str  # e.g. "emails/welcome" -> welcome.html + welcome.txt
    context: dict = field(default_factory=dict)
    category: str | None = CATEGORY_MARKETING
    user: object = None
    restaurant: object = None
    campaign: object = None
    bcc: list = field(default_factory=list)
    attachments: list = field(default_factory=list)  # (filename, bytes, mimetype)
    from_email: str | None = None


def send_email(msg: OutgoingEmail) -> EmailLog:
    """Render, check suppression, send and log one email. Never raises for a send failure."""
    to_email = (msg.to_email or "").strip()
    log = EmailLog(
        email_type=msg.email_type,
        to_email=to_email,
        subject=msg.subject[:255],
        user=msg.user,
        restaurant=msg.restaurant,
        campaign=msg.campaign,
    )

    blocked_scope = msg.category or "__transactional__"
    if not to_email or EmailSuppression.blocks(to_email, blocked_scope):
        log.status = EmailLog.STATUS_SKIPPED
        log.error = "Suppressed" if to_email else "No address"
        log.save()
        return log

    context = {**base_context(), **msg.context, "subject": msg.subject}
    headers = {}
    if msg.category:
        unsub = unsubscribe_url(to_email, msg.category)
        context["unsubscribe_url"] = unsub
        headers["List-Unsubscribe"] = f"<{unsub}>"
        headers["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"

    html_body = render_to_string(f"{msg.template}.html", context)
    text_body = render_to_string(f"{msg.template}.txt", context)

    from_email = msg.from_email or (
        settings.MARKETING_FROM_EMAIL if msg.category == CATEGORY_MARKETING else settings.DEFAULT_FROM_EMAIL
    )
    email = EmailMultiAlternatives(
        subject=msg.subject,
        body=text_body,
        from_email=from_email,
        to=[to_email],
        bcc=[b for b in msg.bcc if b],
        reply_to=[settings.REPLY_TO_EMAIL] if settings.REPLY_TO_EMAIL else None,
        headers=headers,
    )
    email.attach_alternative(html_body, "text/html")
    for filename, content, mimetype in msg.attachments:
        email.attach(filename, content, mimetype)

    try:
        email.send(fail_silently=False)
        log.status = EmailLog.STATUS_SENT
        status = getattr(email, "anymail_status", None)
        if status is not None and getattr(status, "message_id", None):
            log.provider_message_id = str(status.message_id)[:255]
    except Exception as exc:  # network / provider errors are logged, not raised
        logger.exception("Email send failed (%s -> %s)", msg.email_type, to_email)
        log.status = EmailLog.STATUS_FAILED
        log.error = str(exc)[:2000]
    log.save()
    return log


# --------------------------------------------------------------------------- audiences
def consented_diners(city=None):
    """Users who gave marketing consent (flag + timestamp) and are not suppressed."""
    from django.contrib.auth import get_user_model
    from users.consent import consented_profile_q

    User = get_user_model()
    qs = (
        User.objects.filter(is_active=True, is_merchant=False)
        .filter(consented_profile_q("profile__"))
        .exclude(email="")
    )
    if city is not None:
        # v1: no stored diner location yet, so "by city" = diners who saved or used
        # deals at restaurants in that city.
        from django.db.models import Q

        qs = qs.filter(
            Q(saved_restaurants__restaurant__city=city) | Q(deal_uses__deal__restaurant__city=city)
        ).distinct()
    suppressed = EmailSuppression.objects.filter(
        scope__in=[EmailSuppression.SCOPE_ALL, EmailSuppression.SCOPE_MARKETING]
    ).values("email")
    return qs.exclude(email__in=suppressed).order_by("pk")


def owner_restaurants():
    """Active restaurants whose owner has not turned off service emails."""
    from restaurants.models import Restaurant

    return (
        Restaurant.objects.filter(is_active=True, owner_emails_enabled=True)
        .select_related("merchant__user", "city")
        .order_by("pk")
    )


def live_deal_q(now=None, prefix: str = ""):
    """Q for a deal that is live now (same rules as Deal.is_active_now)."""
    from django.db.models import F, Q

    now = now or timezone.now()
    p = prefix
    return Q(**{f"{p}is_active": True, f"{p}start_date__lte": now, f"{p}end_date__gte": now}) & (
        Q(**{f"{p}max_uses__isnull": True}) | Q(**{f"{p}used_count__lt": F(f"{p}max_uses")})
    )


def restaurants_without_live_deal(days: int = 7, now=None):
    """
    Verified, active restaurants listed for at least `days` days where no deal is
    live now and none has been live at any point in the last `days` days.
    """
    from datetime import timedelta

    from django.db.models import Q

    from restaurants.models import Deal

    now = now or timezone.now()
    cutoff = now - timedelta(days=days)
    recently_live = Deal.objects.filter(is_active=True, start_date__lte=now, end_date__gte=cutoff).values(
        "restaurant_id"
    )
    live_now = Deal.objects.filter(live_deal_q(now)).values("restaurant_id")
    return (
        owner_restaurants()
        .filter(verified=True, created_at__lte=cutoff)
        .exclude(Q(pk__in=recently_live) | Q(pk__in=live_now))
    )
