import hashlib
import uuid
from datetime import date

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction

from core.models import TimeStampedModel


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


class AgreementVersion(models.Model):
    version = models.CharField(max_length=10, unique=True)  # "2.0"
    title = models.CharField(max_length=200)  # "Restaurant Partner Agreement"
    body_html = models.TextField(help_text="Template with {{placeholders}}. Only Rajan changes the wording.")
    sha256 = models.CharField(max_length=64, editable=False)  # hash of body_html, set on save
    published_at = models.DateTimeField()
    is_current = models.BooleanField(default=False)

    class Meta:
        ordering = ["-published_at"]

    def __str__(self):
        return f"{self.title} v{self.version}{' (current)' if self.is_current else ''}"

    def save(self, *args, **kwargs):
        self.sha256 = sha256_text(self.body_html)
        with transaction.atomic():
            if self.is_current:
                AgreementVersion.objects.exclude(pk=self.pk).filter(is_current=True).update(is_current=False)
            super().save(*args, **kwargs)

    @classmethod
    def current(cls):
        return cls.objects.filter(is_current=True).first()


class AcceptanceQuerySet(models.QuerySet):
    def delete(self):
        raise ValidationError("Agreement acceptance records are never deleted.")

    def live(self):
        """The record that applies now for each restaurant (not replaced, restaurant not deleted)."""
        return self.filter(superseded_by__isnull=True, restaurant__isnull=False)


class AgreementAcceptance(TimeStampedModel):
    METHOD_ONLINE = "online"
    METHOD_PAPER = "paper"
    METHOD_CHOICES = [(METHOD_ONLINE, "Online (I agree + OTP)"), (METHOD_PAPER, "Paper signature")]

    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Waiting for approval"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
    ]

    # Snapshot fields: fixed at creation, never edited afterwards.
    SNAPSHOT_FIELDS = (
        "restaurant_id", "user_id", "version_id", "method",
        "restaurant_name", "restaurant_address", "restaurant_mobile", "restaurant_email",
        "accepted_by_name", "accepted_at", "otp_channel", "otp_verified_at",
        "ip_address", "user_agent", "document_sha256",
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)  # "Acceptance reference"
    # SET_NULL (not PROTECT) so a merchant can still delete their account or a restaurant:
    # the signed record keeps its own snapshot (name, address, email, signer) and the PDF.
    restaurant = models.ForeignKey(
        "restaurants.Restaurant", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="agreement_acceptances",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="agreement_acceptances",
    )
    version = models.ForeignKey(AgreementVersion, on_delete=models.PROTECT, related_name="acceptances")
    method = models.CharField(max_length=10, choices=METHOD_CHOICES, default=METHOD_ONLINE)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)

    # snapshot of the details at the moment of acceptance (do not read live values later)
    restaurant_name = models.CharField(max_length=200)
    restaurant_address = models.TextField()
    restaurant_mobile = models.CharField(max_length=30, blank=True)
    restaurant_email = models.EmailField()
    accepted_by_name = models.CharField(max_length=150)
    accepted_at = models.DateTimeField()  # stored UTC, shown Europe/London
    otp_channel = models.CharField(max_length=20, blank=True)  # "email" or "sms" ("" for paper)
    otp_verified_at = models.DateTimeField(null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True)
    document_sha256 = models.CharField(max_length=64)  # copy of version.sha256

    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    pdf = models.FileField(upload_to="agreements/%Y/%m/", blank=True)  # generated (online) or scan (paper)
    emailed_at = models.DateTimeField(null=True, blank=True)
    delivery_error = models.TextField(blank=True, help_text="Last PDF/email failure, if any.")

    # business tracking
    is_founding_partner = models.BooleanField(default=False)
    activation_date = models.DateField(null=True, blank=True)  # listing goes live (clause 5.1)
    activation_emailed_at = models.DateTimeField(null=True, blank=True)
    reel_delivered_at = models.DateField(null=True, blank=True)
    paid_start_date = models.DateField(null=True, blank=True)  # clause 4.2
    commitment_end_date = models.DateField(null=True, blank=True)  # paid_start_date + 6 months (clause 5.3)
    paid_plan_notice_sent_at = models.DateTimeField(null=True, blank=True)
    superseded_by = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="supersedes"
    )

    objects = AcceptanceQuerySet.as_manager()

    class Meta:
        ordering = ["-accepted_at"]
        indexes = [models.Index(fields=["restaurant", "status"])]

    def __str__(self):
        return f"{self.restaurant_name} v{self.version.version} ({self.get_status_display()})"

    # ------------------------------------------------------------- integrity
    def clean(self):
        super().clean()
        if self.is_founding_partner:
            cap = settings.AGREEMENT_FOUNDING_PARTNER_CAP
            others = (
                AgreementAcceptance.objects.live()
                .filter(is_founding_partner=True)
                .exclude(restaurant_id=self.restaurant_id)
                .values("restaurant_id")
                .distinct()
                .count()
            )
            if others >= cap:
                raise ValidationError(
                    {"is_founding_partner": f"All {cap} Founding Partner places are taken."}
                )
        if self.paid_start_date and self.commitment_end_date and self.commitment_end_date < self.paid_start_date:
            raise ValidationError({"commitment_end_date": "Must be after the paid start date."})

    def save(self, *args, **kwargs):
        if not self._state.adding:
            original = AgreementAcceptance.objects.filter(pk=self.pk).values(*self.SNAPSHOT_FIELDS).first()
            if original:
                changed = [f for f in self.SNAPSHOT_FIELDS if original[f] != getattr(self, f)]
                if changed:
                    raise ValidationError(f"Acceptance details are read-only after creation ({', '.join(changed)}).")
        if self.is_founding_partner:
            self.clean()  # the 50 cap is enforced on every save, not only in forms
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Agreement acceptance records are never deleted.")

    # ------------------------------------------------------------- helpers
    @property
    def reference(self) -> str:
        return str(self.id)


def add_months(start: date, months: int) -> date:
    """Calendar months, clamped to the last day of the month (31 Aug + 6 = 28/29 Feb)."""
    import calendar

    month_index = start.month - 1 + months
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


class EarlyExitCharge(TimeStampedModel):
    """Clause 5.4: unpaid months of the 6-month Commitment Period x £50, capped at £200 (+ VAT)."""

    acceptance = models.ForeignKey(AgreementAcceptance, on_delete=models.PROTECT, related_name="early_exit_charges")
    months_unpaid = models.PositiveSmallIntegerField()
    net_amount = models.DecimalField(max_digits=8, decimal_places=2)
    vat_amount = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    total_amount = models.DecimalField(max_digits=8, decimal_places=2)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    emailed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Early exit {self.acceptance.restaurant_name}: £{self.total_amount}"
