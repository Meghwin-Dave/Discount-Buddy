from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.template.response import TemplateResponse
from django.utils import timezone
from django.utils.html import format_html

from .billing import COMMITMENT_MONTHS, early_exit_amounts, early_exit_months_unpaid, months_paid_so_far
from .models import AgreementAcceptance, AgreementVersion, EarlyExitCharge, add_months
from .services import approve, reject


# --------------------------------------------------------------------------- versions
class PublishVersionForm(forms.Form):
    effective_date = forms.DateField(
        help_text="Date the new version takes effect (at least 30 days from today, clause 14).",
        widget=forms.DateInput(attrs={"type": "date"}),
    )

    def clean_effective_date(self):
        value = self.cleaned_data["effective_date"]
        if value < timezone.localdate() + timedelta(days=30):
            raise forms.ValidationError("Must be at least 30 days from today.")
        return value


@admin.register(AgreementVersion)
class AgreementVersionAdmin(admin.ModelAdmin):
    list_display = ("version", "title", "is_current", "published_at", "sha256_short", "read_link")
    readonly_fields = ("sha256", "read_link")
    actions = ("publish_and_notify",)

    def get_readonly_fields(self, request, obj=None):
        # Once anyone has accepted a version, its text is frozen (the hash proves what they saw).
        if obj and obj.acceptances.exists():
            return ("version", "title", "body_html", "sha256", "published_at", "read_link")
        return self.readonly_fields

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="SHA-256")
    def sha256_short(self, obj):
        return f"{obj.sha256[:12]}…" if obj.sha256 else ""

    @admin.display(description="Read")
    def read_link(self, obj):
        if not obj or not obj.pk:
            return ""
        return format_html('<a href="/merchant/api/agreements/read/{}" target="_blank">Open</a>', obj.version)

    @admin.action(description="Make current and email restaurants on older versions (clause 14)")
    def publish_and_notify(self, request, queryset):
        from .tasks import send_agreement_update_notices

        if queryset.count() != 1:
            self.message_user(request, "Choose exactly one version.", messages.ERROR)
            return None
        version = queryset.first()
        form = PublishVersionForm(request.POST if "effective_date" in request.POST else None)
        if form.is_bound and form.is_valid():
            version.is_current = True
            version.published_at = timezone.now()
            version.save()
            effective = form.cleaned_data["effective_date"].isoformat()
            transaction.on_commit(lambda: send_agreement_update_notices.delay(version.pk, effective))
            self.message_user(request, f"v{version.version} is now current; notices are being emailed.")
            return None
        return TemplateResponse(
            request,
            "admin/agreements/action_form.html",
            {**self.admin_site.each_context(request), "title": f"Publish v{version.version}", "form": form,
             "objects": [version], "action": "publish_and_notify",
             "action_checkbox_name": admin.helpers.ACTION_CHECKBOX_NAME, "opts": self.model._meta,
             "intro": "Existing restaurants will see an in-app banner for 30 days and get a notice email."},
        )


# --------------------------------------------------------------------------- acceptances
class PaidPlanForm(forms.Form):
    paid_start_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))

    def clean_paid_start_date(self):
        value = self.cleaned_data["paid_start_date"]
        if value < timezone.localdate() + timedelta(days=30):
            raise forms.ValidationError("Clause 4.2: the Paid Start Date must be at least 30 days from today.")
        return value


class PaperAcceptanceForm(forms.ModelForm):
    class Meta:
        model = AgreementAcceptance
        fields = "__all__"

    def clean(self):
        data = super().clean()
        if not self.instance.pk and not data.get("pdf"):
            raise forms.ValidationError("Upload the scanned signed PDF for a paper acceptance.")
        return data


class SupersededFilter(admin.SimpleListFilter):
    title = "record"
    parameter_name = "live"

    def lookups(self, request, model_admin):
        return (("live", "Current record"), ("old", "Replaced by a newer version"))

    def queryset(self, request, queryset):
        if self.value() == "live":
            return queryset.filter(superseded_by__isnull=True)
        if self.value() == "old":
            return queryset.filter(superseded_by__isnull=False)
        return queryset


@admin.register(AgreementAcceptance)
class AgreementAcceptanceAdmin(admin.ModelAdmin):
    form = PaperAcceptanceForm
    list_display = (
        "restaurant_name", "version", "method", "status", "accepted_at", "approved_at",
        "activation_date", "is_founding_partner", "emailed_at", "delivery_problem",
    )
    list_filter = ("status", "method", "is_founding_partner", "version", SupersededFilter)
    search_fields = ("restaurant_name", "restaurant_email", "accepted_by_name", "id")
    raw_id_fields = ("restaurant", "user", "superseded_by")
    date_hierarchy = "accepted_at"
    actions = ("approve_selected", "reject_selected", "resend_agreement", "send_paid_plan_notice", "raise_early_exit_invoice")

    # Fields admin may change after creation (brief section 3).
    EDITABLE_AFTER_CREATE = (
        "status", "pdf", "is_founding_partner", "activation_date", "reel_delivered_at",
        "paid_start_date", "commitment_end_date", "superseded_by",
    )
    ALWAYS_READONLY = (
        "id", "approved_at", "approved_by", "emailed_at", "delivery_error", "activation_emailed_at",
        "paid_plan_notice_sent_at", "created_at", "updated_at",
    )

    fieldsets = (
        ("Restaurant (snapshot at acceptance)", {"fields": (
            "id", "restaurant", "user", "version", "method", "restaurant_name", "restaurant_address",
            "restaurant_mobile", "restaurant_email", "accepted_by_name",
        )}),
        ("Acceptance record", {"fields": (
            "accepted_at", "otp_channel", "otp_verified_at", "ip_address", "user_agent", "document_sha256",
        )}),
        ("Approval and copy", {"fields": (
            "status", "approved_at", "approved_by", "pdf", "emailed_at", "delivery_error",
        )}),
        ("Business tracking", {"fields": (
            "is_founding_partner", "activation_date", "activation_emailed_at", "reel_delivered_at",
            "paid_start_date", "commitment_end_date", "paid_plan_notice_sent_at", "superseded_by",
        )}),
        ("Timestamps", {"fields": ("created_at", "updated_at"), "classes": ("collapse",)}),
    )

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            # "Add paper acceptance": type the details from the paper; approval fields are automatic.
            return self.ALWAYS_READONLY + ("method", "status", "otp_channel", "otp_verified_at",
                                           "ip_address", "user_agent", "document_sha256")
        editable = set(self.EDITABLE_AFTER_CREATE)
        if obj.method == AgreementAcceptance.METHOD_ONLINE:
            editable.discard("pdf")  # generated, not uploaded
        all_fields = [f.name for f in self.model._meta.fields]
        return tuple(f for f in all_fields if f not in editable) + ("created_at", "updated_at")

    def get_changeform_initial_data(self, request):
        initial = super().get_changeform_initial_data(request)
        current = AgreementVersion.current()
        if current:
            initial.setdefault("version", current.pk)
        initial.setdefault("user", request.user.pk)
        return initial

    def has_delete_permission(self, request, obj=None):
        return False

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    @admin.display(description="Problem")
    def delivery_problem(self, obj):
        return format_html('<span style="color:#ba2121">{}</span>', obj.delivery_error[:60]) if obj.delivery_error else ""

    def save_model(self, request, obj, form, change):
        from .tasks import send_activation_email

        if not change:
            # Paper acceptance
            obj.method = AgreementAcceptance.METHOD_PAPER
            obj.status = AgreementAcceptance.STATUS_APPROVED
            obj.approved_at = timezone.now()
            obj.approved_by = request.user
            obj.otp_channel = ""
            obj.document_sha256 = obj.version.sha256
            super().save_model(request, obj, form, change)
            return

        previous = AgreementAcceptance.objects.get(pk=obj.pk)
        became_approved = previous.status != obj.status and obj.status == AgreementAcceptance.STATUS_APPROVED
        if became_approved:
            obj.status = previous.status  # let approve() do it properly (sets approved_*, queues the copy)
        super().save_model(request, obj, form, change)
        if became_approved:
            approve(obj, request.user)
        if obj.activation_date and obj.activation_date != previous.activation_date:
            transaction.on_commit(lambda: send_activation_email.delay(str(obj.pk)))

    # ----------------------------------------------------------------- actions
    @admin.action(description="Approve (sends the signed PDF by email)")
    def approve_selected(self, request, queryset):
        done = sum(approve(a, request.user) for a in queryset.filter(status=AgreementAcceptance.STATUS_PENDING))
        self.message_user(request, f"{done} acceptance(s) approved. The signed copies are being emailed.")

    @admin.action(description="Reject (nothing is sent)")
    def reject_selected(self, request, queryset):
        done = sum(reject(a, request.user) for a in queryset.filter(status=AgreementAcceptance.STATUS_PENDING))
        self.message_user(request, f"{done} acceptance(s) rejected.")

    @admin.action(description="Resend agreement (re-make PDF and email it again)")
    def resend_agreement(self, request, queryset):
        from .tasks import send_agreement_copy

        n = 0
        for acceptance in queryset.filter(status=AgreementAcceptance.STATUS_APPROVED, method=AgreementAcceptance.METHOD_ONLINE):
            transaction.on_commit(lambda pk=str(acceptance.pk): send_agreement_copy.delay(pk, force=True))
            n += 1
        self.message_user(request, f"Resending {n} agreement(s).")

    @admin.action(description="Send paid-plan notice (clause 4.2)")
    def send_paid_plan_notice(self, request, queryset):
        from .tasks import send_paid_plan_notice as task

        rows = list(queryset.filter(status=AgreementAcceptance.STATUS_APPROVED, superseded_by__isnull=True))
        if not rows:
            self.message_user(request, "Choose approved, current acceptance records.", messages.ERROR)
            return None
        form = PaidPlanForm(request.POST if "paid_start_date" in request.POST else None)
        if form.is_bound and form.is_valid():
            start = form.cleaned_data["paid_start_date"]
            end = add_months(start, COMMITMENT_MONTHS)
            for acceptance in rows:
                acceptance.paid_start_date = start
                acceptance.commitment_end_date = end
                acceptance.save(update_fields=["paid_start_date", "commitment_end_date", "updated_at"])
                transaction.on_commit(lambda pk=str(acceptance.pk): task.delay(pk))
            self.message_user(request, f"Paid plan from {start:%d %b %Y} (commitment ends {end:%d %b %Y}) sent to {len(rows)} restaurant(s).")
            return None
        return TemplateResponse(
            request,
            "admin/agreements/action_form.html",
            {**self.admin_site.each_context(request), "title": "Send paid-plan notice", "form": form,
             "objects": rows, "action": "send_paid_plan_notice",
             "action_checkbox_name": admin.helpers.ACTION_CHECKBOX_NAME, "opts": self.model._meta,
             "intro": f"£{settings.PAID_PLAN_MONTHLY_FEE_GBP}/month. The 6-month Commitment Period end date is set automatically."},
        )

    @admin.action(description="Raise early-exit invoice (clause 5.4)")
    def raise_early_exit_invoice(self, request, queryset):
        from .tasks import send_early_exit_invoice

        rows = list(queryset.filter(status=AgreementAcceptance.STATUS_APPROVED, superseded_by__isnull=True))
        already = [a for a in rows if a.early_exit_charges.exists()]
        rows = [a for a in rows if a not in already]
        if already:
            self.message_user(
                request,
                "Already invoiced, skipped: " + ", ".join(a.restaurant_name for a in already),
                messages.WARNING,
            )
        if not rows:
            self.message_user(request, "Choose approved, current acceptance records not invoiced yet.", messages.ERROR)
            return None
        today = timezone.localdate()
        quotes = []
        for acceptance in rows:
            # 0 in the Free Period or after the Commitment has ended (admin can still override).
            default_unpaid = early_exit_months_unpaid(acceptance, today)
            unpaid = request.POST.get(f"unpaid_{acceptance.pk}", default_unpaid)
            try:
                unpaid = max(0, min(COMMITMENT_MONTHS, int(unpaid)))
            except (TypeError, ValueError):
                unpaid = default_unpaid
            net, vat, total = early_exit_amounts(unpaid)
            quotes.append({"acceptance": acceptance, "unpaid": unpaid, "net": net, "vat": vat, "total": total})

        if request.POST.get("confirm") == "yes":
            created = 0
            for q in quotes:
                if q["total"] <= 0 or q["acceptance"].early_exit_charges.exists():
                    continue
                charge = EarlyExitCharge.objects.create(
                    acceptance=q["acceptance"], months_unpaid=q["unpaid"], net_amount=q["net"],
                    vat_amount=q["vat"], total_amount=q["total"], created_by=request.user,
                )
                transaction.on_commit(lambda pk=charge.pk: send_early_exit_invoice.delay(pk))
                created += 1
            self.message_user(request, f"{created} early-exit invoice(s) raised and emailed.")
            return None
        return TemplateResponse(
            request,
            "admin/agreements/early_exit_confirm.html",
            {**self.admin_site.each_context(request), "title": "Raise early-exit invoice", "quotes": quotes,
             "cap": settings.EARLY_EXIT_CAP_GBP, "fee": settings.PAID_PLAN_MONTHLY_FEE_GBP,
             "vat_registered": settings.VAT_REGISTERED,
             "action_checkbox_name": admin.helpers.ACTION_CHECKBOX_NAME, "opts": self.model._meta},
        )


@admin.register(EarlyExitCharge)
class EarlyExitChargeAdmin(admin.ModelAdmin):
    list_display = ("acceptance", "months_unpaid", "net_amount", "vat_amount", "total_amount", "emailed_at", "created_at")
    readonly_fields = [f.name for f in EarlyExitCharge._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


# --------------------------------------------------------------------------- restaurant list helpers
def live_acceptance_subquery(field):
    return Subquery(
        AgreementAcceptance.objects.filter(restaurant=OuterRef("pk"), superseded_by__isnull=True)
        .exclude(status=AgreementAcceptance.STATUS_REJECTED)
        .order_by("-accepted_at")
        .values(field)[:1]
    )


class AgreementStatusFilter(admin.SimpleListFilter):
    title = "partner agreement"
    parameter_name = "agreement"

    def lookups(self, request, model_admin):
        return (("pending", "Waiting for approval"), ("approved", "Approved"), ("none", "No agreement"))

    def queryset(self, request, queryset):
        live = AgreementAcceptance.objects.filter(superseded_by__isnull=True).exclude(
            status=AgreementAcceptance.STATUS_REJECTED
        )
        if self.value() == "pending":
            return queryset.filter(pk__in=live.filter(status=AgreementAcceptance.STATUS_PENDING).values("restaurant_id"))
        if self.value() == "approved":
            return queryset.filter(pk__in=live.filter(status=AgreementAcceptance.STATUS_APPROVED).values("restaurant_id"))
        if self.value() == "none":
            return queryset.exclude(pk__in=live.values("restaurant_id"))
        return queryset


class RestaurantAgreementAdminMixin:
    """Agreement columns, filters and the Approve action for RestaurantAdmin."""

    AGREEMENT_COLUMNS = (
        "agreement_version", "agreement_method", "agreement_status", "agreement_accepted_on",
        "agreement_approved_on", "agreement_activation_date", "agreement_founding_partner",
    )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _ag_version=live_acceptance_subquery("version__version"),
            _ag_method=live_acceptance_subquery("method"),
            _ag_status=live_acceptance_subquery("status"),
            _ag_accepted=live_acceptance_subquery("accepted_at"),
            _ag_approved=live_acceptance_subquery("approved_at"),
            _ag_activation=live_acceptance_subquery("activation_date"),
            _ag_founding=live_acceptance_subquery("is_founding_partner"),
        )

    @admin.display(description="Agreement", ordering="_ag_version")
    def agreement_version(self, obj):
        return f"v{obj._ag_version}" if obj._ag_version else "—"

    @admin.display(description="Method")
    def agreement_method(self, obj):
        return dict(AgreementAcceptance.METHOD_CHOICES).get(obj._ag_method, "—")

    @admin.display(description="Agreement status", ordering="_ag_status")
    def agreement_status(self, obj):
        return dict(AgreementAcceptance.STATUS_CHOICES).get(obj._ag_status, "No agreement")

    @admin.display(description="Accepted on", ordering="_ag_accepted")
    def agreement_accepted_on(self, obj):
        return timezone.localtime(obj._ag_accepted).strftime("%d %b %Y") if obj._ag_accepted else "—"

    @admin.display(description="Approved on", ordering="_ag_approved")
    def agreement_approved_on(self, obj):
        return timezone.localtime(obj._ag_approved).strftime("%d %b %Y") if obj._ag_approved else "—"

    @admin.display(description="Activation date", ordering="_ag_activation")
    def agreement_activation_date(self, obj):
        return obj._ag_activation.strftime("%d %b %Y") if obj._ag_activation else "—"

    @admin.display(description="Founding partner", boolean=True)
    def agreement_founding_partner(self, obj):
        return bool(obj._ag_founding)

    @admin.action(description="Approve restaurant (verify + approve agreement + email signed PDF)")
    def approve_restaurant(self, request, queryset):
        from .services import live_acceptance

        verified = approved = missing = 0
        for restaurant in queryset:
            if not restaurant.verified:
                restaurant.verified = True
                restaurant.save(update_fields=["verified", "updated_at"])
                verified += 1
            acceptance = live_acceptance(restaurant)
            if acceptance is None:
                missing += 1
            elif acceptance.status == AgreementAcceptance.STATUS_PENDING:
                approved += approve(acceptance, request.user)
        self.message_user(request, f"{verified} restaurant(s) verified, {approved} agreement(s) approved.")
        if missing:
            self.message_user(
                request,
                f"{missing} restaurant(s) have no partner agreement yet (ask them to accept it in the app, "
                "or add a paper acceptance).",
                messages.WARNING,
            )
