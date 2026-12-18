from django.db import transaction
from django.utils import timezone

from .models import AgreementAcceptance

CHECKBOX_TEXT = (
    "I have read and agree to the DiscountBuddy Restaurant Partner Agreement (v{version}), "
    "and I confirm I am authorised to accept it on behalf of my business."
)
OTP_SCREEN_TEXT = "Enter the code we sent to confirm your acceptance."
THANKS_TEXT = (
    "Thanks! We're reviewing your restaurant. You'll receive your signed agreement by email once you're approved."
)


def client_ip(request):
    """First address in X-Forwarded-For (set by our proxy), else REMOTE_ADDR."""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    ip = forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR", "")
    from django.core.validators import validate_ipv46_address
    from django.core.exceptions import ValidationError

    try:
        validate_ipv46_address(ip)
    except ValidationError:
        return None
    return ip


def restaurant_address_line(restaurant) -> str:
    parts = [p.strip() for p in (restaurant.address or "", restaurant.postcode or "") if p and p.strip()]
    if len(parts) == 2 and parts[1].lower() in parts[0].lower():
        parts = parts[:1]  # postcode already typed into the address
    return ", ".join(parts)


def accepted_by_name(user) -> str:
    return (user.get_full_name() or "").strip() or user.username or user.email


def live_acceptance(restaurant):
    return (
        AgreementAcceptance.objects.live()
        .filter(restaurant=restaurant)
        .exclude(status=AgreementAcceptance.STATUS_REJECTED)
        .select_related("version")
        .order_by("-accepted_at")
        .first()
    )


@transaction.atomic
def create_online_acceptance(*, request, restaurant, version, otp):
    """
    One transaction: snapshot the details, link OTP info, IP, user agent and the
    document fingerprint. Accepting a newer version supersedes the old record.
    """
    user = request.user
    profile = getattr(user, "profile", None)
    previous = live_acceptance(restaurant)
    acceptance = AgreementAcceptance.objects.create(
        restaurant=restaurant,
        user=user,
        version=version,
        method=AgreementAcceptance.METHOD_ONLINE,
        status=AgreementAcceptance.STATUS_PENDING,
        restaurant_name=restaurant.name,
        restaurant_address=restaurant_address_line(restaurant),
        restaurant_mobile=(restaurant.phone or getattr(profile, "phone_number", "") or "").strip(),
        # The email the one-time code was sent to and verified at.
        restaurant_email=otp.email,
        accepted_by_name=accepted_by_name(user),
        accepted_at=timezone.now(),
        otp_channel="email",
        otp_verified_at=otp.verified_at,
        ip_address=client_ip(request),
        user_agent=(request.META.get("HTTP_USER_AGENT") or "")[:1000],
        document_sha256=version.sha256,
    )
    if previous and previous.version_id != version.id:
        previous.superseded_by = acceptance
        previous.save(update_fields=["superseded_by", "updated_at"])
        # An already-approved partner accepting an updated version needs no fresh review:
        # keep their dates/status and send them the signed copy of the new version straight away
        # (otherwise a later "Reject" would leave the restaurant with no agreement at all).
        if previous.status == AgreementAcceptance.STATUS_APPROVED:
            acceptance.is_founding_partner = previous.is_founding_partner
            acceptance.activation_date = previous.activation_date
            acceptance.reel_delivered_at = previous.reel_delivered_at
            acceptance.paid_start_date = previous.paid_start_date
            acceptance.commitment_end_date = previous.commitment_end_date
            acceptance.save()
            approve(acceptance, previous.approved_by)
    return acceptance


def approve(acceptance, by_user, *, send_copy=True):
    """Approve -> status/approved_at/approved_by, then queue the PDF + email."""
    from .tasks import send_agreement_copy

    if acceptance.status == AgreementAcceptance.STATUS_APPROVED:
        return False
    acceptance.status = AgreementAcceptance.STATUS_APPROVED
    acceptance.approved_at = timezone.now()
    acceptance.approved_by = by_user
    acceptance.save(update_fields=["status", "approved_at", "approved_by", "updated_at"])
    if send_copy and acceptance.method == AgreementAcceptance.METHOD_ONLINE:
        transaction.on_commit(lambda: send_agreement_copy.delay(str(acceptance.pk)))
    return True


def reject(acceptance, by_user):
    """Reject: no PDF, no email."""
    if acceptance.status == AgreementAcceptance.STATUS_APPROVED:
        return False
    acceptance.status = AgreementAcceptance.STATUS_REJECTED
    acceptance.approved_by = by_user
    acceptance.save(update_fields=["status", "approved_by", "updated_at"])
    return True
