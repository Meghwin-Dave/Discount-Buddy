import uuid

from django.conf import settings
from django.db import models

from core.models import TimeStampedModel


class EmailCampaign(TimeStampedModel):
    """One manual email send written by an admin. Mirrors notifications.AdminNotificationCampaign."""

    AUDIENCE_DINERS_ALL_OPTED_IN = "diners_all_opted_in"
    AUDIENCE_DINERS_BY_CITY = "diners_by_city"
    AUDIENCE_RESTAURANT_OWNERS_ALL = "restaurant_owners_all"
    AUDIENCE_RESTAURANTS_NO_LIVE_DEAL = "restaurants_no_live_deal"
    AUDIENCE_CHOICES = [
        (AUDIENCE_DINERS_ALL_OPTED_IN, "Diners: everyone who opted in"),
        (AUDIENCE_DINERS_BY_CITY, "Diners: opted in, by city"),
        (AUDIENCE_RESTAURANT_OWNERS_ALL, "Restaurant owners: all"),
        (AUDIENCE_RESTAURANTS_NO_LIVE_DEAL, "Restaurant owners: no live deal for 7+ days"),
    ]
    DINER_AUDIENCES = (AUDIENCE_DINERS_ALL_OPTED_IN, AUDIENCE_DINERS_BY_CITY)

    STATUS_DRAFT = "draft"
    STATUS_QUEUED = "queued"
    STATUS_SCHEDULED = "scheduled"
    STATUS_SENDING = "sending"
    STATUS_SENT = "sent"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_DRAFT, "Draft"),
        (STATUS_QUEUED, "Queued"),
        (STATUS_SCHEDULED, "Scheduled"),
        (STATUS_SENDING, "Sending"),
        (STATUS_SENT, "Sent"),
        (STATUS_FAILED, "Failed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="email_campaigns"
    )
    subject = models.CharField(max_length=200)
    preheader = models.CharField(
        max_length=200, blank=True, help_text="Optional preview line shown next to the subject in the inbox."
    )
    body_markdown = models.TextField(
        help_text="Markdown. Merge fields: {{ first_name }}, {{ restaurant_name }} (falls back to “there”)."
    )
    audience = models.CharField(max_length=40, choices=AUDIENCE_CHOICES, default=AUDIENCE_DINERS_ALL_OPTED_IN)
    city = models.ForeignKey(
        "restaurants.City", on_delete=models.SET_NULL, null=True, blank=True, related_name="email_campaigns"
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True)
    scheduled_at = models.DateTimeField(null=True, blank=True, db_index=True)
    recipient_count = models.PositiveIntegerField(default=0)
    sent_count = models.PositiveIntegerField(default=0)
    error_message = models.TextField(blank=True)
    test_sent_to = models.EmailField(
        blank=True, help_text="“Send test to me” sends ONLY to this address (defaults to your own email)."
    )
    test_sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.subject} ({self.get_audience_display()})"

    @property
    def is_diner_audience(self) -> bool:
        return self.audience in self.DINER_AUDIENCES


class EmailLog(TimeStampedModel):
    TYPE_WELCOME = "welcome"
    TYPE_WEEKLY_DIGEST = "weekly_digest"
    TYPE_NO_DEAL_REMINDER = "no_deal_reminder"
    TYPE_WEEKLY_OWNER_REPORT = "weekly_owner_report"
    TYPE_CAMPAIGN = "campaign"
    TYPE_CAMPAIGN_TEST = "campaign_test"
    TYPE_OTP = "otp"
    TYPE_AGREEMENT_COPY = "agreement_copy"
    TYPE_AGREEMENT_NOTICE = "agreement_notice"
    TYPE_CHOICES = [
        (TYPE_WELCOME, "Welcome (diner)"),
        (TYPE_WEEKLY_DIGEST, "Weekly digest (diner)"),
        (TYPE_NO_DEAL_REMINDER, "No-live-deal reminder (owner)"),
        (TYPE_WEEKLY_OWNER_REPORT, "Weekly report (owner)"),
        (TYPE_CAMPAIGN, "Campaign"),
        (TYPE_CAMPAIGN_TEST, "Campaign test"),
        (TYPE_OTP, "OTP"),
        (TYPE_AGREEMENT_COPY, "Signed partner agreement"),
        (TYPE_AGREEMENT_NOTICE, "Partner agreement notice"),
    ]

    STATUS_QUEUED = "queued"
    STATUS_SENT = "sent"
    STATUS_BOUNCED = "bounced"
    STATUS_COMPLAINED = "complained"
    STATUS_FAILED = "failed"
    STATUS_SKIPPED = "skipped"
    STATUS_CHOICES = [
        (STATUS_QUEUED, "Queued"),
        (STATUS_SENT, "Sent"),
        (STATUS_BOUNCED, "Bounced"),
        (STATUS_COMPLAINED, "Complained"),
        (STATUS_FAILED, "Failed"),
        (STATUS_SKIPPED, "Skipped (suppressed)"),
    ]
    # Statuses that mean "this email went out" for idempotency checks.
    DELIVERED_STATUSES = (STATUS_QUEUED, STATUS_SENT, STATUS_BOUNCED, STATUS_COMPLAINED)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    campaign = models.ForeignKey(EmailCampaign, on_delete=models.SET_NULL, null=True, blank=True, related_name="logs")
    email_type = models.CharField(max_length=40, choices=TYPE_CHOICES, db_index=True)
    to_email = models.EmailField()
    subject = models.CharField(max_length=255, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="email_logs"
    )
    restaurant = models.ForeignKey(
        "restaurants.Restaurant", on_delete=models.SET_NULL, null=True, blank=True, related_name="email_logs"
    )
    provider_message_id = models.CharField(max_length=255, blank=True, db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_QUEUED, db_index=True)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["to_email", "email_type", "created_at"])]

    def __str__(self):
        return f"{self.email_type} -> {self.to_email} ({self.status})"


class EmailSuppression(TimeStampedModel):
    REASON_UNSUBSCRIBE = "unsubscribe"
    REASON_BOUNCE = "bounce"
    REASON_COMPLAINT = "complaint"
    REASON_MANUAL = "manual"
    REASON_CHOICES = [
        (REASON_UNSUBSCRIBE, "Unsubscribed"),
        (REASON_BOUNCE, "Bounced"),
        (REASON_COMPLAINT, "Spam complaint"),
        (REASON_MANUAL, "Added manually"),
    ]

    SCOPE_ALL = "all"
    SCOPE_MARKETING = "marketing"
    SCOPE_OWNER_SERVICE = "owner_service"
    SCOPE_CHOICES = [
        (SCOPE_ALL, "All email"),
        (SCOPE_MARKETING, "Marketing (diner) email"),
        (SCOPE_OWNER_SERVICE, "Restaurant owner service email"),
    ]

    email = models.EmailField(unique=True)
    reason = models.CharField(max_length=20, choices=REASON_CHOICES, default=REASON_MANUAL)
    scope = models.CharField(max_length=20, choices=SCOPE_CHOICES, default=SCOPE_ALL)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.email} ({self.scope}, {self.reason})"

    def save(self, *args, **kwargs):
        self.email = (self.email or "").strip().lower()
        super().save(*args, **kwargs)

    # ------------------------------------------------------------------ helpers
    @classmethod
    def blocks(cls, email: str, scope: str) -> bool:
        """True if an address must not receive email of this scope."""
        if not email:
            return True
        row = cls.objects.filter(email=email.strip().lower()).first()
        if row is None:
            return False
        return row.scope == cls.SCOPE_ALL or row.scope == scope

    @classmethod
    def suppress(cls, email: str, scope: str, reason: str, note: str = ""):
        """
        Add (or widen) a suppression. One row per address: a second scope, or a
        bounce/complaint, widens it to 'all'.
        """
        email = (email or "").strip().lower()
        if not email:
            return None
        row, created = cls.objects.get_or_create(
            email=email, defaults={"scope": scope, "reason": reason, "note": note[:255]}
        )
        if not created:
            hard = reason in (cls.REASON_BOUNCE, cls.REASON_COMPLAINT)
            if hard or (row.scope != scope and row.scope != cls.SCOPE_ALL):
                row.scope = cls.SCOPE_ALL
            if hard or row.reason == cls.REASON_UNSUBSCRIBE:
                row.reason = reason
            row.note = (note or row.note)[:255]
            row.save()
        return row

    @classmethod
    def lift_unsubscribe(cls, email: str, scope: str) -> None:
        """Re-subscribe: remove an unsubscribe for this scope. Bounces/complaints stay."""
        email = (email or "").strip().lower()
        row = cls.objects.filter(email=email, reason=cls.REASON_UNSUBSCRIBE).first()
        if row is None:
            return
        if row.scope == scope:
            row.delete()
        elif row.scope == cls.SCOPE_ALL:
            # They had unsubscribed from both kinds; keep the other one.
            other = cls.SCOPE_OWNER_SERVICE if scope == cls.SCOPE_MARKETING else cls.SCOPE_MARKETING
            row.scope = other
            row.save(update_fields=["scope", "updated_at"])
