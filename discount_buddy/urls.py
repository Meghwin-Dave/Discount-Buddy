from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from rest_framework import permissions
from drf_yasg.views import get_schema_view
from drf_yasg import openapi

from users.web_views import DeleteAccountPageView

schema_view = get_schema_view(
    openapi.Info(
        title="Discount Buddy API",
        default_version="v1",
        description="API documentation for Discount Buddy platform",
    ),
    public=True,
    permission_classes=(permissions.AllowAny,),
)

urlpatterns = [
    path("admin/", admin.site.urls),
    # Public Google Play account-deletion page (not the in-app API)
    path("delete-account/", DeleteAccountPageView.as_view(), name="delete-account"),
    path("delete-account", DeleteAccountPageView.as_view()),
    # ===================== Admin / App APIs =====================
    path("admin/api/", include("configs.urls")),
    path("api/v1/admin/analytics/", include("core.analytics_urls")),
    path("api/v1/admin/", include("configs.urls")),
    path("api/v1/user/", include("configs.urls")),
    path("user/api/configs/", include("configs.urls")),

    # ===================== User-facing APIs =====================
    path("user/api/core/", include("core.urls")),
    path("user/api/users/", include("users.urls")),
    path("user/api/vouchers/", include("vouchers.user_urls")),
    path("user/api/wallet/", include("wallet.urls")),
    path("user/api/restaurants/", include("restaurants.user_urls")),
    path("user/api/notifications/", include("notifications.urls")),
    path("user/api/notifications", include("notifications.urls")),
    path("api/app/", include("configs.urls")),
    path("api/restaurants/", include("restaurants.user_urls")),

    # ===================== Email: unsubscribe page + provider webhooks =====================
    path("email/", include("emails.urls")),

    # ===================== Public website API (anonymous, CORS) =====================
    path("api/web/v1/", include("website.urls")),

    # ===================== Merchant-facing APIs =====================
    path("merchant/api/core/", include("core.urls")),
    path("merchant/api/users/", include("users.urls")),
    path("merchant/api/vouchers/", include("vouchers.merchant_urls")),
    path("merchant/api/restaurants/", include("restaurants.merchant_urls")),
    path("merchant/api/notifications/", include("notifications.urls")),
    path("merchant/api/notifications", include("notifications.urls")),
    path("merchant/api/configs/", include("configs.urls")),
    path("merchant/api/agreements/", include("agreements.urls")),
    # path("api/orders/", include("orders.urls")),
    # path("api/marketplace/", include("marketplace.urls")),
    path(
        "user/api/docs/swagger/",
        schema_view.with_ui("swagger", cache_timeout=0),
        name="schema-swagger-ui-user",
    ),
    path(
        "user/api/docs/redoc/",
        schema_view.with_ui("redoc", cache_timeout=0),
        name="schema-redoc-user",
    ),
    path(
        "merchant/api/docs/swagger/",
        schema_view.with_ui("swagger", cache_timeout=0),
        name="schema-swagger-ui-merchant",
    ),
    path(
        "merchant/api/docs/redoc/",
        schema_view.with_ui("redoc", cache_timeout=0),
        name="schema-redoc-merchant",
    ),
]

# Serve static and media files in development
if settings.DEBUG:
    from django.contrib.staticfiles.urls import staticfiles_urlpatterns
    urlpatterns += staticfiles_urlpatterns()
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

# Bounce / complaint / unsubscribe webhooks, e.g. /anymail/brevo/tracking/.
# Only mounted once ANYMAIL_WEBHOOK_SECRET is set, so nobody can post fake bounces.
if settings.ANYMAIL.get("WEBHOOK_SECRET"):
    urlpatterns += [path("anymail/", include("anymail.urls"))]
