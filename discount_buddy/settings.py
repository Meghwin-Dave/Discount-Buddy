import os
from pathlib import Path
from datetime import timedelta

from dotenv import load_dotenv
from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

# Load environment variables from .env file at project root (if present)
load_dotenv(BASE_DIR / ".env")


def env(name, default=""):
    """Environment value, treating an empty value as unset."""
    return os.environ.get(name) or default


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "change-me-in-production")

# Off unless explicitly enabled: local development sets DJANGO_DEBUG=True in .env.
DEBUG = env("DJANGO_DEBUG", "False").lower() == "true"

if not DEBUG and SECRET_KEY == "change-me-in-production":
    # Don't crash prod, but make the misconfiguration loud: a missing/mismatched
    # key between web and worker processes invalidates every issued JWT.
    import logging as _logging
    _logging.getLogger(__name__).warning(
        "DJANGO_SECRET_KEY is not set; using the insecure default. "
        "Set the same DJANGO_SECRET_KEY on every web/worker process."
    )

# Comma-separated, e.g. DJANGO_ALLOWED_HOSTS=discountbuddy.markitupgroup.com
ALLOWED_HOSTS = [
    host.strip()
    for host in env(
        "DJANGO_ALLOWED_HOSTS",
        "localhost,127.0.0.1,[::1]" if DEBUG else "discountbuddy.markitupgroup.com",
    ).split(",")
    if host.strip()
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sites",
    # Third-party
    "rest_framework",
    "rest_framework.authtoken",
    "rest_framework_simplejwt.token_blacklist",
    "django_filters",
    "drf_yasg",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.google",
    "dj_rest_auth",
    "dj_rest_auth.registration",
    "corsheaders",
    # Local apps
    "core.apps.CoreConfig",
    "users",
    "vouchers",
    "wallet",
    "restaurants",
    "notifications",
    "configs",
    "website",
    "emails.apps.EmailsConfig",
    "agreements.apps.AgreementsConfig",
    "anymail",
    # "orders",
    # "marketplace",
]

SITE_ID = 1

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "discount_buddy.urls"

# Automatically append trailing slashes to URLs (production sets DJANGO_APPEND_SLASH=True)
APPEND_SLASH = env("DJANGO_APPEND_SLASH", "False").lower() == "true"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "discount_buddy.wsgi.application"

if os.environ.get("DB_ENGINE", "sqlite") == "postgres":
    # Credentials come only from the environment (.env); there is no default password.
    if not env("POSTGRES_PASSWORD"):
        raise ImproperlyConfigured("DB_ENGINE=postgres requires POSTGRES_PASSWORD to be set.")
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env("POSTGRES_DB", "discountbuddy"),
            "USER": env("POSTGRES_USER", "admin"),
            "PASSWORD": env("POSTGRES_PASSWORD"),
            # For Docker use POSTGRES_HOST=db
            "HOST": env("POSTGRES_HOST", "localhost"),
            "PORT": env("POSTGRES_PORT", "5432"),
        }
    }
else:
    # Default to SQLite for local development (no external DB needed)
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

LANGUAGE_CODE = "en-us"

# Datetimes are stored in UTC; this only controls how they are rendered to users
# (notification copy, admin, templates) and how naive input is interpreted.
TIME_ZONE = "Europe/London"

USE_I18N = True

USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_USER_MODEL = "users.User"

# Google OAuth – set in .env (never commit real values)
GOOGLE_OAUTH_CLIENT_ID = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "")
GOOGLE_OAUTH_CLIENT_SECRET = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "")
GOOGLE_OAUTH_ANDROID_CLIENT_ID = os.environ.get("GOOGLE_OAUTH_ANDROID_CLIENT_ID", "")
GOOGLE_OAUTH_IOS_CLIENT_ID = os.environ.get("GOOGLE_OAUTH_IOS_CLIENT_ID", "")

# List of all allowed client IDs for token verification (e.g. from mobile apps)
GOOGLE_OAUTH_ALLOWED_CLIENT_IDS = [
    cid for cid in [
        GOOGLE_OAUTH_CLIENT_ID,
        GOOGLE_OAUTH_ANDROID_CLIENT_ID,
        GOOGLE_OAUTH_IOS_CLIENT_ID
    ] if cid
]

# Apple Sign In
APPLE_OAUTH_CLIENT_ID = os.environ.get("APPLE_OAUTH_CLIENT_ID", "com.discountbuddy.iosapp")
APPLE_OAUTH_ALLOWED_CLIENT_IDS = [APPLE_OAUTH_CLIENT_ID]

# Email configuration (for OTP and notifications)
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = os.environ.get("EMAIL_HOST", "smtp.hostinger.com")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "465"))
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "False").lower() == "true"
EMAIL_USE_SSL = os.environ.get("EMAIL_USE_SSL", "True").lower() == "true"
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "info@markitupgroup.com")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
DEFAULT_FROM_EMAIL = os.environ.get(
    "DEFAULT_FROM_EMAIL", "Discount Buddy <info@markitupgroup.com>"
)

# ---------------------------------------------------------------------------
# Email provider (django-anymail). Leave EMAIL_PROVIDER unset to keep the SMTP
# mailbox above (fine for OTPs, NOT for bulk). Set it once the provider is chosen:
#   EMAIL_PROVIDER=brevo|postmark|amazon_ses|mailgun|sendgrid
#   ANYMAIL_API_KEY=<key>  ANYMAIL_WEBHOOK_SECRET=<user:password for the webhook URL>
# ---------------------------------------------------------------------------
EMAIL_PROVIDER = env("EMAIL_PROVIDER").strip().lower()
_ANYMAIL_PROVIDERS = {
    # provider: (backend, anymail key setting name)
    "brevo": ("anymail.backends.brevo.EmailBackend", "BREVO_API_KEY"),
    "postmark": ("anymail.backends.postmark.EmailBackend", "POSTMARK_SERVER_TOKEN"),
    "amazon_ses": ("anymail.backends.amazon_ses.EmailBackend", None),  # uses AWS_* env / IAM role
    "mailgun": ("anymail.backends.mailgun.EmailBackend", "MAILGUN_API_KEY"),
    "sendgrid": ("anymail.backends.sendgrid.EmailBackend", "SENDGRID_API_KEY"),
}
ANYMAIL = {}
if EMAIL_PROVIDER:
    if EMAIL_PROVIDER not in _ANYMAIL_PROVIDERS:
        raise ImproperlyConfigured(
            f"EMAIL_PROVIDER must be one of {', '.join(_ANYMAIL_PROVIDERS)} (got {EMAIL_PROVIDER!r})."
        )
    EMAIL_BACKEND, _key_name = _ANYMAIL_PROVIDERS[EMAIL_PROVIDER]
    if _key_name:
        ANYMAIL[_key_name] = env("ANYMAIL_API_KEY")
    if EMAIL_PROVIDER == "mailgun" and env("MAILGUN_SENDER_DOMAIN"):
        ANYMAIL["MAILGUN_SENDER_DOMAIN"] = env("MAILGUN_SENDER_DOMAIN")
    if EMAIL_PROVIDER == "amazon_ses":
        ANYMAIL["AMAZON_SES_CLIENT_PARAMS"] = {"region_name": env("AWS_SES_REGION", "eu-west-2")}
if env("ANYMAIL_WEBHOOK_SECRET"):
    ANYMAIL["WEBHOOK_SECRET"] = env("ANYMAIL_WEBHOOK_SECRET")

# Marketing (diner) email can come from a different From, e.g. "Rajan from DiscountBuddy <hello@...>".
MARKETING_FROM_EMAIL = env("MARKETING_FROM_EMAIL", DEFAULT_FROM_EMAIL)
REPLY_TO_EMAIL = env("REPLY_TO_EMAIL", "discountbuddy@markitupgroup.com")
# Shown in every email footer (PECR: sender identity + contact address).
EMAIL_CONTACT_ADDRESS = env("EMAIL_CONTACT_ADDRESS", "discountbuddy@markitupgroup.com")
COMPANY_LEGAL_NAME = "MarkitUp Group Ltd"
COMPANY_NUMBER = "16979278"
COMPANY_POSTAL_ADDRESS = (
    "Office 339, Regus Admirals Park, Victory Way, Crossways Business Park, Dartford, Kent, England, DA2 6QD"
)
SUPPORT_WHATSAPP = env("SUPPORT_WHATSAPP")
# Public base URL of this backend (used for unsubscribe links in emails).
BACKEND_PUBLIC_URL = env("BACKEND_PUBLIC_URL", "https://discountbuddy.markitupgroup.com").rstrip("/")
EMAIL_LOGO_URL = env("EMAIL_LOGO_URL", "https://discountbuddyapp.co.uk/assets/img/icon.png")
# Where "Open the app" / "Open merchant app" buttons go (store page or a smart link).
APP_DOWNLOAD_URL = env("APP_DOWNLOAD_URL", "https://discountbuddyapp.co.uk/")
MERCHANT_APP_URL = env("MERCHANT_APP_URL", APP_DOWNLOAD_URL)
# Bulk sending pace (keep under the provider's rate limit).
EMAIL_CAMPAIGN_BATCH_SIZE = int(env("EMAIL_CAMPAIGN_BATCH_SIZE", "100"))
EMAIL_BATCH_PAUSE_SECONDS = float(env("EMAIL_BATCH_PAUSE_SECONDS", "1"))
# Online partner agreement: every signed copy is Bcc'd here.
AGREEMENT_COPY_BCC = env("AGREEMENT_COPY_BCC", "discountbuddy@markitupgroup.com")
AGREEMENT_FOUNDING_PARTNER_CAP = 50
PAID_PLAN_MONTHLY_FEE_GBP = 50
EARLY_EXIT_CAP_GBP = 200
VAT_REGISTERED = env("VAT_REGISTERED", "False").lower() == "true"
VAT_RATE_PERCENT = int(env("VAT_RATE_PERCENT", "20"))

# django-allauth
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]
ACCOUNT_EMAIL_REQUIRED = True
ACCOUNT_USERNAME_REQUIRED = True
ACCOUNT_AUTHENTICATION_METHOD = "email"
ACCOUNT_EMAIL_VERIFICATION = "optional"
SOCIALACCOUNT_AUTO_SIGNUP = True
SOCIALACCOUNT_EMAIL_REQUIRED = True

# Google provider for allauth (web OAuth flow)
SOCIALACCOUNT_PROVIDERS = {
    "google": {
        "APP": {
            "client_id": GOOGLE_OAUTH_CLIENT_ID,
            "secret": GOOGLE_OAUTH_CLIENT_SECRET,
        },
        "SCOPE": [
            "profile",
            "email",
        ],
    }
}

# dj-rest-auth: use JWT
REST_AUTH = {
    "USE_JWT": True,
    "JWT_AUTH_HTTPONLY": False,
    "JWT_AUTH_COOKIE": None,
    "JWT_AUTH_REFRESH_COOKIE": None,
}
REST_AUTH_REGISTER_SERIALIZERS = {}

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
    ),
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 20,
    "EXCEPTION_HANDLER": "users.throttles.friendly_exception_handler",
    # Throttle classes are opted into per view (users/throttles.py); these are
    # only the rates. Generous on purpose: shared mobile/office IPs are common.
    "DEFAULT_THROTTLE_RATES": {
        "auth_ip": "30/min",
        "username_check": "60/min",
        "partner_request": "5/hour",
        "otp_send": "6/hour",
        "otp_verify": "10/hour",
        # Public marketing-website API (website app)
        "web_read": os.environ.get("WEB_READ_RATE", "240/min"),
        "web_form": os.environ.get("WEB_FORM_RATE", "10/hour"),
    },
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ],
}

# Number of reverse proxies in front of Django (e.g. 1 for nginx only). DRF's
# throttles use it to pick the real client IP from X-Forwarded-For; leave unset
# if unsure (a wrong value makes every user share one rate-limit bucket).
if os.environ.get("NUM_PROXIES", "").isdigit():
    REST_FRAMEWORK["NUM_PROXIES"] = int(os.environ["NUM_PROXIES"])

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=int(os.environ.get("JWT_ACCESS_LIFETIME_MINUTES", "30"))),
    # Refresh token lifetime is a *sliding* window: every refresh returns a new
    # refresh token (ROTATE_REFRESH_TOKENS) so active users are never forced out.
    "REFRESH_TOKEN_LIFETIME": timedelta(days=int(os.environ.get("JWT_REFRESH_LIFETIME_DAYS", "30"))),
    "ROTATE_REFRESH_TOKENS": os.environ.get("JWT_ROTATE_REFRESH_TOKENS", "True").lower() == "true",
    # Keep False by default: older app builds ignore the rotated refresh token and
    # keep re-using the original one; blacklisting it would log them out after the
    # first refresh. It also avoids races between concurrent refresh calls.
    "BLACKLIST_AFTER_ROTATION": os.environ.get("JWT_BLACKLIST_AFTER_ROTATION", "False").lower() == "true",
    "ALGORITHM": "HS256",
    "SIGNING_KEY": SECRET_KEY,
    "AUTH_HEADER_TYPES": ("Bearer",),
}

# Cache configuration
# Use Redis in production, local memory cache in development
if DEBUG or not os.environ.get("REDIS_URL"):
    # Use local memory cache for development
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "unique-snowflake",
        }
    }
    # Use database sessions in development (no Redis needed)
    SESSION_ENGINE = "django.contrib.sessions.backends.db"
else:
    # Use Redis in production
    CACHES = {
        "default": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": os.environ.get("REDIS_URL", "redis://redis:6379/1"),
            "OPTIONS": {
                "CLIENT_CLASS": "django_redis.client.DefaultClient",
            },
        }
    }
    SESSION_ENGINE = "django.contrib.sessions.backends.cached_db"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "[{levelname}] {asctime} {name} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
}

# ---------------------------------------------------------------------------
# Public website (static marketing site on another origin)
# ---------------------------------------------------------------------------
# CORS is only enabled for the anonymous website API and the legacy partner
# form endpoint; the authenticated app/merchant APIs are never exposed cross-origin.
CORS_URLS_REGEX = r"^/(api/web/|user/api/restaurants/partner-requests).*$"
CORS_ALLOWED_ORIGINS = [
    o.strip()
    for o in os.environ.get(
        "WEBSITE_ORIGINS", "https://discountbuddyapp.co.uk,https://www.discountbuddyapp.co.uk"
    ).split(",")
    if o.strip()
]
if DEBUG:
    CORS_ALLOWED_ORIGIN_REGEXES = [r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"]
CORS_ALLOW_METHODS = ("GET", "POST", "OPTIONS")
CORS_ALLOW_CREDENTIALS = False
CORS_PREFLIGHT_MAX_AGE = 86400
# Public URL of the marketing website (used for sitemap links).
WEBSITE_BASE_URL = os.environ.get("WEBSITE_BASE_URL", "https://discountbuddyapp.co.uk")
# Absolute base for media URLs returned to the website, e.g. https://discountbuddy.markitupgroup.com
# (leave blank to derive from the request host).
PUBLIC_MEDIA_BASE_URL = os.environ.get("PUBLIC_MEDIA_BASE_URL", "")

# Security settings for production, overridable by env
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# Production sets SECURE_SSL_REDIRECT=True and SECURE_HSTS_SECONDS in .env.
SECURE_SSL_REDIRECT = env("SECURE_SSL_REDIRECT", "False").lower() == "true"
SECURE_HSTS_SECONDS = int(env("SECURE_HSTS_SECONDS", "0"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False
# In development (DEBUG=True), cookies don't need to be secure (HTTP is fine)
# In production (DEBUG=False), cookies should be secure (HTTPS only)
CSRF_COOKIE_SECURE = os.environ.get("CSRF_COOKIE_SECURE", "False" if DEBUG else "True").lower() == "true"
SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "False" if DEBUG else "True").lower() == "true"
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True

# Swagger/OpenAPI settings
SWAGGER_SETTINGS = {
    "SECURITY_DEFINITIONS": {
        "Bearer": {
            "type": "apiKey",
            "name": "Authorization",
            "in": "header",
            "description": "JWT Authorization header using the Bearer scheme. Example: \"Authorization: Bearer {token}\"",
        }
    },
    "USE_SESSION_AUTH": False,
}

# ============================================================================
# NOTIFICATIONS & PUSH NOTIFICATIONS
# ============================================================================

# Firebase Cloud Messaging (FCM) for push notifications
# Firebase service account credentials
FIREBASE_CREDENTIALS_PATH = BASE_DIR / "firebase-credentials.json"

# Optional Gemini drafts for admin promo notifications. Send still works without this.
GEMINI_API_KEY = (os.environ.get("GEMINI_API_KEY") or "").strip().strip('"').strip("'")

# GA4 Data API for the admin owner dashboard. Credentials path is env-only.
GA4_PROPERTY_ID = (os.environ.get("GA4_PROPERTY_ID") or "").strip()

# ============================================================================
# CELERY CONFIGURATION (for async push notifications)
# ============================================================================
# Celery is REQUIRED for production to handle push notifications asynchronously
# For development without Celery, push notifications will be skipped gracefully

# Celery broker URL (Redis recommended for production)
REDIS_URL = os.environ.get("REDIS_URL") or os.environ.get("CELERY_BROKER_URL")

if not REDIS_URL:
    # No Redis configured (local dev / tests): run tasks inline with a memory broker
    CELERY_BROKER_URL = "memory://"
    CELERY_RESULT_BACKEND = None
    CELERY_TASK_ALWAYS_EAGER = True
else:
    # Use Redis in production or if URL is provided
    CELERY_BROKER_URL = REDIS_URL or "redis://localhost:6379/0"
    CELERY_RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND", CELERY_BROKER_URL)
    # Set to False in production to ensure true async processing
    CELERY_TASK_ALWAYS_EAGER = os.environ.get("CELERY_TASK_ALWAYS_EAGER", "False").lower() == "true"

CELERY_TASK_EAGER_PROPAGATES = True

# Celery settings
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 30 * 60  # 30 minutes

# Celery task retry settings: retries are configured per task (see
# notifications/tasks.py: autoretry_for / retry_backoff). Reliability against a
# killed worker (e.g. OOM on a small EC2 box) comes from acks_late.
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True

# Note: To run Celery worker in development:
# celery -A discount_buddy worker --loglevel=info
# To run Celery beat (for scheduled tasks):
# celery -A discount_buddy beat --loglevel=info

# Periodic schedules
CELERY_BEAT_SCHEDULE = {
    "send-booking-reminders": {
        "task": "restaurants.tasks.send_booking_reminders",
        "schedule": crontab(minute="*/5"),
    },
    "send-due-admin-notification-campaigns": {
        "task": "notifications.tasks.send_due_admin_campaigns",
        "schedule": crontab(minute="*"),
    },
    # Email system (times are Europe/London via CELERY_TIMEZONE)
    "send-due-email-campaigns": {
        "task": "emails.tasks.send_due_email_campaigns",
        "schedule": crontab(minute="*"),
    },
    "send-no-deal-reminders": {
        "task": "emails.tasks.send_no_deal_reminders",
        "schedule": crontab(hour=15, minute=30),
    },
    "send-weekly-owner-reports": {
        "task": "emails.tasks.send_weekly_owner_reports",
        "schedule": crontab(day_of_week="mon", hour=10, minute=0),
    },
    "send-weekly-diner-digest": {
        "task": "emails.tasks.send_weekly_diner_digest",
        "schedule": crontab(day_of_week="thu", hour=17, minute=0),
    },
}

# Table bookings: how long one booking holds a table when counting auto-confirmed
# tables against Restaurant.auto_confirm_table_limit.
BOOKING_TABLE_TURN_MINUTES = int(env("BOOKING_TABLE_TURN_MINUTES", "120"))

# Auto-creating mystery visits stays off until the mystery-guest flow is in use:
# when on, it creates a visit for every active, verified restaurant daily at 03:00
# (respecting required_visit_gap). Enable with ENABLE_MYSTERY_VISIT_AUTO_ASSIGN=True.
if env("ENABLE_MYSTERY_VISIT_AUTO_ASSIGN", "False").lower() == "true":
    CELERY_BEAT_SCHEDULE["assign-monthly-mystery-visits"] = {
        "task": "restaurants.tasks.assign_monthly_mystery_visits",
        "schedule": crontab(hour=3, minute=0),
    }

# ============================================================================
# IMAGE PROCESSING
# ============================================================================
IMAGE_MAX_SIZE_MB = int(os.environ.get("IMAGE_MAX_SIZE_MB", "10"))
IMAGE_MAX_PIXELS = int(os.environ.get("IMAGE_MAX_PIXELS", "40000000"))

IMAGE_SIZES = {
    "medium": 800,
    "large": 1920,
}

WEBP_QUALITY = {
    "medium": int(os.environ.get("WEBP_QUALITY_MEDIUM", "82")),
    "large": int(os.environ.get("WEBP_QUALITY_LARGE", "85")),
}

WEBP_METHOD = int(os.environ.get("WEBP_METHOD", "4"))

