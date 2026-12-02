"""Content and lead-capture models for the public marketing website.

Restaurant, deal and review data is NOT duplicated here: the website reads it
live from the `restaurants` app. These models only hold what the website owns:
editable site settings, FAQs, contact enquiries and city waitlist sign-ups.
"""
from django.core.cache import cache
from django.db import models

from core.models import TimeStampedModel


class SiteSettings(TimeStampedModel):
    """Singleton with the public links and contact details shown on the website."""

    CACHE_KEY = "website:site-settings"

    app_store_url = models.URLField(blank=True)
    play_store_url = models.URLField(blank=True)
    contact_email = models.EmailField(
        blank=True, help_text="Shown on the website and receives contact-form enquiries."
    )
    partner_email = models.EmailField(
        blank=True, help_text="Receives restaurant partner enquiries. Falls back to contact email."
    )
    instagram_url = models.URLField(blank=True)
    tiktok_url = models.URLField(blank=True)
    facebook_url = models.URLField(blank=True)
    linkedin_url = models.URLField(blank=True)
    x_url = models.URLField(blank=True, verbose_name="X / Twitter URL")
    founding_partner_slots = models.PositiveIntegerField(
        default=50,
        help_text="Size of the founding-partner programme. Remaining slots are computed from live partners.",
    )

    class Meta:
        verbose_name = "Site settings"
        verbose_name_plural = "Site settings"

    def __str__(self):
        return "Website settings"

    def save(self, *args, **kwargs):
        self.pk = 1  # singleton
        super().save(*args, **kwargs)
        cache.delete(self.CACHE_KEY)

    def delete(self, *args, **kwargs):  # pragma: no cover - singleton is never deleted
        return None

    @classmethod
    def load(cls):
        obj = cache.get(cls.CACHE_KEY)
        if obj is None:
            obj, _ = cls.objects.get_or_create(pk=1)
            cache.set(cls.CACHE_KEY, obj, 300)
        return obj


class FAQ(TimeStampedModel):
    AUDIENCE_DINERS = "diners"
    AUDIENCE_PARTNERS = "partners"
    AUDIENCE_ACCOUNT = "account"
    AUDIENCE_CHOICES = [
        (AUDIENCE_DINERS, "For diners"),
        (AUDIENCE_PARTNERS, "For restaurants"),
        (AUDIENCE_ACCOUNT, "App & account"),
    ]

    audience = models.CharField(max_length=20, choices=AUDIENCE_CHOICES, db_index=True)
    question = models.CharField(max_length=255)
    answer = models.TextField()
    order = models.PositiveIntegerField(default=0)
    is_published = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ["audience", "order", "id"]
        verbose_name = "FAQ"
        verbose_name_plural = "FAQs"

    def __str__(self):
        return self.question


class ContactMessage(TimeStampedModel):
    TOPIC_GENERAL = "general"
    TOPIC_SUPPORT = "support"
    TOPIC_DEAL = "deal"
    TOPIC_PARTNER = "partner"
    TOPIC_PRESS = "press"
    TOPIC_CAREERS = "careers"
    TOPIC_PRIVACY = "privacy"
    TOPIC_CHOICES = [
        (TOPIC_GENERAL, "General question"),
        (TOPIC_SUPPORT, "App support"),
        (TOPIC_DEAL, "Problem with a deal or booking"),
        (TOPIC_PARTNER, "Restaurant partnership"),
        (TOPIC_PRESS, "Press & media"),
        (TOPIC_CAREERS, "Careers"),
        (TOPIC_PRIVACY, "Privacy & data"),
    ]

    STATUS_NEW = "new"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_RESOLVED = "resolved"
    STATUS_CHOICES = [
        (STATUS_NEW, "New"),
        (STATUS_IN_PROGRESS, "In progress"),
        (STATUS_RESOLVED, "Resolved"),
    ]

    name = models.CharField(max_length=120)
    email = models.EmailField()
    topic = models.CharField(max_length=20, choices=TOPIC_CHOICES, default=TOPIC_GENERAL)
    message = models.TextField(max_length=5000)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_NEW, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_topic_display()} — {self.name}"


class WaitlistSignup(TimeStampedModel):
    """Someone asking to be told when deals launch (optionally in a specific city)."""

    email = models.EmailField(db_index=True)
    city = models.ForeignKey(
        "restaurants.City", on_delete=models.SET_NULL, null=True, blank=True, related_name="waitlist_signups"
    )
    city_name = models.CharField(max_length=100, blank=True)
    source = models.CharField(max_length=50, blank=True, help_text="Page the sign-up came from")
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["email", "city_name"], name="website_waitlist_unique_email_city"),
        ]

    def __str__(self):
        return f"{self.email} ({self.city_name or 'any city'})"
