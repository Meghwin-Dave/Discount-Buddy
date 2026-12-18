"""Applying an unsubscribe / re-subscribe to the user and restaurant records."""
from django.contrib.auth import get_user_model
from django.db.models import Q

from .models import EmailSuppression


def _users_for(email):
    return get_user_model().objects.filter(email__iexact=email)


def _restaurants_for(email):
    from restaurants.models import Restaurant

    return Restaurant.objects.filter(
        Q(email__iexact=email) | (Q(email="") & Q(merchant__user__email__iexact=email))
    )


def apply_unsubscribe_side_effects(email: str, scope: str) -> None:
    from users.consent import SOURCE_UNSUBSCRIBE, set_marketing_consent

    if scope in (EmailSuppression.SCOPE_MARKETING, EmailSuppression.SCOPE_ALL):
        for user in _users_for(email):
            if getattr(getattr(user, "profile", None), "marketing_opt_in", False):
                set_marketing_consent(user, False, SOURCE_UNSUBSCRIBE)
    if scope in (EmailSuppression.SCOPE_OWNER_SERVICE, EmailSuppression.SCOPE_ALL):
        _restaurants_for(email).update(owner_emails_enabled=False)


def unsubscribe(email: str, scope: str) -> None:
    EmailSuppression.suppress(email, scope, EmailSuppression.REASON_UNSUBSCRIBE, note="unsubscribe link")
    apply_unsubscribe_side_effects(email, scope)


def resubscribe(email: str, scope: str) -> None:
    from users.consent import SOURCE_RESUBSCRIBE_PAGE, set_marketing_consent

    EmailSuppression.lift_unsubscribe(email, scope)
    if scope == EmailSuppression.SCOPE_MARKETING:
        for user in _users_for(email):
            set_marketing_consent(user, True, SOURCE_RESUBSCRIBE_PAGE)
    elif scope == EmailSuppression.SCOPE_OWNER_SERVICE:
        _restaurants_for(email).update(owner_emails_enabled=True)
