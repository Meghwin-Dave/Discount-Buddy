"""
Marketing email consent for diners (PECR regulation 22 + UK GDPR).

A user is consented ONLY IF marketing_opt_in is True AND marketing_consent_at is set.
Rows that are True only because of the old default (no timestamp) are not consent.
Every change goes through set_marketing_consent so the proof fields stay in step.
"""
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import UserProfile

SOURCE_SIGNUP_CHECKBOX = "signup_checkbox"
SOURCE_IN_APP_PROMPT = "in_app_prompt"
SOURCE_SETTINGS_TOGGLE = "settings_toggle"
SOURCE_RESUBSCRIBE_PAGE = "resubscribe_page"
SOURCE_UNSUBSCRIBE = "unsubscribe"
SOURCE_ADMIN = "admin"

APP_SOURCES = (SOURCE_SIGNUP_CHECKBOX, SOURCE_IN_APP_PROMPT, SOURCE_SETTINGS_TOGGLE)


def consented_profile_q(prefix: str = "") -> Q:
    """Q filter for consented profiles; prefix e.g. 'profile__' when filtering Users."""
    return Q(**{f"{prefix}marketing_opt_in": True, f"{prefix}marketing_consent_at__isnull": False})


def set_marketing_consent(user, opt_in: bool, source: str, *, now=None) -> UserProfile:
    """
    Record a consent decision.

    Opting in stamps marketing_consent_at/source (fresh each time consent is given)
    and lifts a previous *unsubscribe* suppression (never a bounce or complaint).
    Opting out clears the flag and the timestamp. The welcome email is queued the
    first time consent is given (the task itself is idempotent).
    """
    now = now or timezone.now()
    profile, _ = UserProfile.objects.get_or_create(user=user)
    was_consented = profile.has_marketing_consent
    fields = ["marketing_opt_in", "marketing_consent_at", "marketing_consent_source"]

    if opt_in:
        profile.marketing_opt_in = True
        if not was_consented:
            profile.marketing_consent_at = now
            profile.marketing_consent_source = source[:40]
    else:
        profile.marketing_opt_in = False
        profile.marketing_consent_at = None
        profile.marketing_consent_source = source[:40]

    # The user's own explicit choice (prompt, settings switch, unsubscribe link) or any
    # opt-in answers the one-time question: never show the prompt afterwards.
    answered_by_user = source != SOURCE_ADMIN
    if profile.marketing_prompt_answered_at is None and (opt_in or answered_by_user):
        profile.marketing_prompt_answered_at = now
        fields.append("marketing_prompt_answered_at")

    profile.save(update_fields=fields)
    # Keep `user.profile` in step so serializers called with this user show the new values.
    user.profile = profile

    if opt_in and not was_consented and user.email:
        from emails.models import EmailSuppression

        EmailSuppression.lift_unsubscribe(user.email, EmailSuppression.SCOPE_MARKETING)

        def queue_welcome():
            from emails.tasks import send_welcome_email

            send_welcome_email.delay(user.pk)

        transaction.on_commit(queue_welcome)

    return profile


def should_show_marketing_prompt(user) -> bool:
    """One-time in-app prompt: diners only, never after any answer or existing consent."""
    profile = getattr(user, "profile", None)
    if profile is None or user.is_merchant:
        return False
    if profile.role != UserProfile.ROLE_CUSTOMER:
        return False
    return profile.marketing_prompt_answered_at is None and not profile.has_marketing_consent
