"""
Email one-time codes, shared by registration and partner-agreement acceptance.

Uses the existing RegistrationOTP model (4 digits, 10 minutes). Sending happens in
a background thread like before so the API answers fast; every send is logged.
"""
import logging
import secrets
import threading
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import close_old_connections
from django.utils import timezone

from .models import RegistrationOTP, UserProfile

logger = logging.getLogger(__name__)

OTP_TTL_MINUTES = 10


def send_otp_email(email: str, subject: str, message: str) -> None:
    """Send in a thread and record it in EmailLog (OTP is transactional: no unsubscribe)."""

    def _send():
        status, error = "sent", ""
        try:
            send_mail(subject, message, settings.DEFAULT_FROM_EMAIL, [email], fail_silently=False)
        except Exception as exc:  # keep the old behaviour: a failed OTP mail never breaks the API
            status, error = "failed", str(exc)[:2000]
            logger.warning("OTP email to %s failed: %s", email, exc)
        try:
            from emails.models import EmailLog

            EmailLog.objects.create(
                email_type=EmailLog.TYPE_OTP, to_email=email, subject=subject[:255], status=status, error=error
            )
        except Exception:
            logger.debug("Could not write OTP EmailLog", exc_info=True)
        finally:
            close_old_connections()

    threading.Thread(target=_send, daemon=True).start()


def issue_email_otp(email: str, role: str = UserProfile.ROLE_CUSTOMER, *, subject: str, intro: str = "") -> RegistrationOTP:
    """Invalidate pending codes for this email, create a new one and email it."""
    RegistrationOTP.objects.filter(email=email, is_verified=False).update(is_verified=True, verified_at=None)
    otp = RegistrationOTP.objects.create(
        email=email,
        role=role,
        otp_code=f"{secrets.randbelow(10000):04d}",
        expires_at=timezone.now() + timedelta(minutes=OTP_TTL_MINUTES),
    )
    message = f"{intro}Your verification code is {otp.otp_code}. It expires in {OTP_TTL_MINUTES} minutes."
    send_otp_email(email, subject, message)
    return otp


def verify_email_otp(email: str, code: str):
    """
    Check a code against the latest pending OTP for this email and consume it.
    Returns (otp, None) on success or (None, error_message).
    """
    otp = RegistrationOTP.objects.filter(email=email, is_verified=False).order_by("-created_at").first()
    if otp is None:
        return None, "No pending verification code. Please request a new one."
    if otp.is_expired:
        return None, "Verification code has expired. Please request a new one."
    if not secrets.compare_digest(otp.otp_code, str(code or "").strip()):
        return None, "Invalid verification code."
    otp.is_verified = True
    otp.verified_at = timezone.now()
    otp.save(update_fields=["is_verified", "verified_at", "updated_at"])
    return otp, None
