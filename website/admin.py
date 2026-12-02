from django.contrib import admin

from .models import FAQ, ContactMessage, SiteSettings, WaitlistSignup


@admin.register(SiteSettings)
class SiteSettingsAdmin(admin.ModelAdmin):
    fieldsets = (
        ("App stores", {"fields": ("app_store_url", "play_store_url")}),
        ("Contact", {"fields": ("contact_email", "partner_email")}),
        ("Social profiles (leave blank to hide)", {"fields": ("instagram_url", "tiktok_url", "facebook_url", "linkedin_url", "x_url")}),
        ("Partners", {"fields": ("founding_partner_slots",)}),
    )

    def has_add_permission(self, request):
        return not SiteSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(FAQ)
class FAQAdmin(admin.ModelAdmin):
    list_display = ("question", "audience", "order", "is_published", "updated_at")
    list_filter = ("audience", "is_published")
    list_editable = ("order", "is_published")
    search_fields = ("question", "answer")


@admin.register(ContactMessage)
class ContactMessageAdmin(admin.ModelAdmin):
    list_display = ("name", "email", "topic", "status", "created_at")
    list_filter = ("status", "topic", "created_at")
    list_editable = ("status",)
    search_fields = ("name", "email", "message")
    readonly_fields = ("name", "email", "topic", "message", "ip_address", "user_agent", "created_at")
    date_hierarchy = "created_at"


@admin.register(WaitlistSignup)
class WaitlistSignupAdmin(admin.ModelAdmin):
    list_display = ("email", "city_name", "source", "created_at")
    list_filter = ("city_name", "source", "created_at")
    search_fields = ("email", "city_name")
    readonly_fields = ("ip_address", "created_at")
    date_hierarchy = "created_at"
