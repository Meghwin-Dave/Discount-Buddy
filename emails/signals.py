"""Provider webhooks (via django-anymail): bounces, complaints, unsubscribes -> suppression."""
import logging

from anymail.signals import tracking
from django.dispatch import receiver

from .models import EmailLog, EmailSuppression

logger = logging.getLogger(__name__)

_EVENT_TO_SUPPRESSION = {
    "bounced": EmailSuppression.REASON_BOUNCE,
    "rejected": EmailSuppression.REASON_BOUNCE,
    "complained": EmailSuppression.REASON_COMPLAINT,
    "unsubscribed": EmailSuppression.REASON_UNSUBSCRIBE,
}
_EVENT_TO_LOG_STATUS = {
    "bounced": EmailLog.STATUS_BOUNCED,
    "rejected": EmailLog.STATUS_BOUNCED,
    "complained": EmailLog.STATUS_COMPLAINED,
}


@receiver(tracking)
def handle_tracking_event(sender, event, esp_name, **kwargs):
    reason = _EVENT_TO_SUPPRESSION.get(event.event_type)
    if not reason or not event.recipient:
        return
    if reason == EmailSuppression.REASON_UNSUBSCRIBE:
        scope = EmailSuppression.SCOPE_MARKETING
    else:
        scope = EmailSuppression.SCOPE_ALL
    EmailSuppression.suppress(event.recipient, scope, reason, note=f"{esp_name} webhook: {event.event_type}")
    if reason == EmailSuppression.REASON_UNSUBSCRIBE:
        from .unsubscribe import apply_unsubscribe_side_effects

        apply_unsubscribe_side_effects(event.recipient, scope)
    status = _EVENT_TO_LOG_STATUS.get(event.event_type)
    if status and event.message_id:
        EmailLog.objects.filter(provider_message_id=event.message_id).update(status=status)
    logger.info("Suppressed %s after %s webhook (%s)", event.recipient, esp_name, event.event_type)
