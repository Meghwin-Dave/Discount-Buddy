from datetime import timedelta

from django.contrib import admin, messages
from django.db import transaction
from django.template.response import TemplateResponse
from django.utils import timezone

from .models import EmailCampaign, EmailLog, EmailSuppression


@admin.register(EmailCampaign)
class EmailCampaignAdmin(admin.ModelAdmin):
    list_display = ("subject", "audience", "city", "status", "scheduled_at", "recipient_count", "sent_count", "created_at")
    list_filter = ("status", "audience")
    search_fields = ("subject",)
    autocomplete_fields = ("city",)
    actions = ("send_test_to_me", "send_now_or_schedule")
    readonly_fields = (
        "status", "recipient_count", "sent_count", "error_message", "test_sent_at", "created_by", "created_at", "updated_at",
    )
    fieldsets = (
        ("Email", {"fields": ("subject", "preheader", "body_markdown")}),
        ("Audience", {"fields": ("audience", "city")}),
        (
            "Sending",
            {
                "fields": ("test_sent_to", "scheduled_at"),
                "description": "1) Save. 2) Use “Send test to me” from the list. 3) Use “Send now / schedule”. "
                "Leave “scheduled at” empty to send straight away (Europe/London time).",
            },
        ),
        ("Status", {"fields": ("status", "recipient_count", "sent_count", "error_message", "test_sent_at", "created_by", "created_at", "updated_at")}),
    )

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj and obj.status not in (EmailCampaign.STATUS_DRAFT, EmailCampaign.STATUS_FAILED):
            fields += ["subject", "preheader", "body_markdown", "audience", "city", "scheduled_at"]
        return fields

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        if not obj.test_sent_to:
            obj.test_sent_to = request.user.email
        super().save_model(request, obj, form, change)

    @admin.action(description="Send test to me (test address only)")
    def send_test_to_me(self, request, queryset):
        from .tasks import send_campaign_test

        for campaign in queryset:
            if not campaign.test_sent_to:
                campaign.test_sent_to = request.user.email
                campaign.save(update_fields=["test_sent_to", "updated_at"])
            send_campaign_test.delay(str(campaign.pk))
            self.message_user(request, f"Test of “{campaign.subject}” sent to {campaign.test_sent_to}.")

    @admin.action(description="Send now / schedule")
    def send_now_or_schedule(self, request, queryset):
        from .tasks import campaign_recipients, send_email_campaign_task

        # A campaign stuck in "sending" (worker restarted or killed) can be resumed after 6 hours;
        # people who already got it are skipped, so nobody receives it twice.
        stale = timezone.now() - timedelta(hours=6)
        campaigns = [
            c for c in queryset
            if c.status in (EmailCampaign.STATUS_DRAFT, EmailCampaign.STATUS_FAILED)
            or (c.status == EmailCampaign.STATUS_SENDING and c.updated_at < stale)
        ]
        skipped = queryset.count() - len(campaigns)
        if skipped:
            self.message_user(request, f"{skipped} campaign(s) already queued or sent were skipped.", messages.WARNING)
        if not campaigns:
            return None

        if request.POST.get("confirm") != "yes":
            rows = [(c, sum(1 for _ in campaign_recipients(c))) for c in campaigns]
            return TemplateResponse(
                request,
                "admin/emails/confirm_send.html",
                {
                    **self.admin_site.each_context(request),
                    "title": "Confirm email send",
                    "rows": rows,
                    "queryset": campaigns,
                    "action_checkbox_name": admin.helpers.ACTION_CHECKBOX_NAME,
                    "opts": self.model._meta,
                },
            )

        now = timezone.now()
        for campaign in campaigns:
            if campaign.audience == EmailCampaign.AUDIENCE_DINERS_BY_CITY and not campaign.city_id:
                self.message_user(request, f"“{campaign.subject}”: choose a city first.", messages.ERROR)
                continue
            if campaign.scheduled_at and campaign.scheduled_at > now:
                campaign.status = EmailCampaign.STATUS_SCHEDULED
                campaign.save(update_fields=["status", "updated_at"])
                self.message_user(
                    request, f"“{campaign.subject}” scheduled for {timezone.localtime(campaign.scheduled_at):%d %b %Y %H:%M}."
                )
            else:
                campaign.status = EmailCampaign.STATUS_QUEUED
                campaign.save(update_fields=["status", "updated_at"])
                transaction.on_commit(lambda cid=str(campaign.pk): send_email_campaign_task.delay(cid))
                self.message_user(request, f"“{campaign.subject}” is sending now.")
        return None


@admin.register(EmailLog)
class EmailLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "email_type", "to_email", "status", "restaurant", "campaign")
    list_filter = ("email_type", "status", ("created_at", admin.DateFieldListFilter))
    search_fields = ("to_email", "provider_message_id", "subject")
    date_hierarchy = "created_at"
    raw_id_fields = ("user", "restaurant", "campaign")

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(EmailSuppression)
class EmailSuppressionAdmin(admin.ModelAdmin):
    list_display = ("email", "scope", "reason", "note", "created_at")
    list_filter = ("scope", "reason")
    search_fields = ("email",)
