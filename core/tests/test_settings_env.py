"""Settings read from the environment (run in a subprocess so .env/os.environ don't leak)."""
import json
import os
import subprocess
import sys
from pathlib import Path

from django.test import SimpleTestCase

BASE_DIR = Path(__file__).resolve().parents[2]

PROBE = """
import json
from django.conf import settings
db = settings.DATABASES["default"]
print(json.dumps({
    "DEBUG": settings.DEBUG,
    "ALLOWED_HOSTS": settings.ALLOWED_HOSTS,
    "APPEND_SLASH": settings.APPEND_SLASH,
    "SECURE_SSL_REDIRECT": settings.SECURE_SSL_REDIRECT,
    "SECURE_HSTS_SECONDS": settings.SECURE_HSTS_SECONDS,
    "DB": {k: db.get(k) for k in ("ENGINE", "NAME", "USER", "PASSWORD", "HOST", "PORT")},
    "BEAT": sorted(settings.CELERY_BEAT_SCHEDULE),
    "EAGER": settings.CELERY_TASK_ALWAYS_EAGER,
}, default=str))
"""

# Keys this test controls; anything else from the real environment is kept (PATH etc.).
CONTROLLED = (
    "DJANGO_DEBUG", "DJANGO_ALLOWED_HOSTS", "DJANGO_APPEND_SLASH", "SECURE_SSL_REDIRECT",
    "SECURE_HSTS_SECONDS", "DB_ENGINE", "POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD",
    "POSTGRES_HOST", "POSTGRES_PORT", "REDIS_URL", "CELERY_BROKER_URL",
    "ENABLE_MYSTERY_VISIT_AUTO_ASSIGN",
)


def load_settings(**env):
    child_env = {k: v for k, v in os.environ.items() if k not in CONTROLLED}
    # Explicit empty values win over .env (python-dotenv does not override set variables).
    child_env.update({k: "" for k in CONTROLLED})
    child_env.update(env)
    child_env["DJANGO_SETTINGS_MODULE"] = "discount_buddy.settings"
    code = "import django; django.setup()\n" + PROBE
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=BASE_DIR, env=child_env, capture_output=True, text=True
    )
    return result


class SettingsEnvTests(SimpleTestCase):
    def test_defaults_are_production_safe(self):
        result = load_settings()
        self.assertEqual(result.returncode, 0, result.stderr)
        cfg = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertFalse(cfg["DEBUG"])
        self.assertEqual(cfg["ALLOWED_HOSTS"], ["discountbuddy.markitupgroup.com"])
        self.assertFalse(cfg["APPEND_SLASH"])
        self.assertEqual(cfg["DB"]["ENGINE"], "django.db.backends.sqlite3")
        self.assertNotIn("assign-monthly-mystery-visits", cfg["BEAT"])
        self.assertIn("send-due-admin-notification-campaigns", cfg["BEAT"])
        self.assertIn("send-booking-reminders", cfg["BEAT"])
        self.assertTrue(cfg["EAGER"])  # no Redis configured -> tasks run inline

    def test_debug_defaults_to_local_hosts(self):
        result = load_settings(DJANGO_DEBUG="True")
        self.assertEqual(result.returncode, 0, result.stderr)
        cfg = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(cfg["DEBUG"])
        self.assertEqual(cfg["ALLOWED_HOSTS"], ["localhost", "127.0.0.1", "[::1]"])

    def test_production_env_values(self):
        result = load_settings(
            DJANGO_DEBUG="False",
            DJANGO_ALLOWED_HOSTS="discountbuddy.markitupgroup.com, api.example.com",
            DJANGO_APPEND_SLASH="True",
            SECURE_SSL_REDIRECT="True",
            SECURE_HSTS_SECONDS="86400",
            DB_ENGINE="postgres",
            POSTGRES_DB="dbname",
            POSTGRES_USER="dbuser",
            POSTGRES_PASSWORD="s3cret",
            POSTGRES_HOST="dbhost",
            POSTGRES_PORT="6543",
            ENABLE_MYSTERY_VISIT_AUTO_ASSIGN="True",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        cfg = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(cfg["ALLOWED_HOSTS"], ["discountbuddy.markitupgroup.com", "api.example.com"])
        self.assertTrue(cfg["APPEND_SLASH"])
        self.assertTrue(cfg["SECURE_SSL_REDIRECT"])
        self.assertEqual(cfg["SECURE_HSTS_SECONDS"], 86400)
        self.assertEqual(
            cfg["DB"],
            {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": "dbname",
                "USER": "dbuser",
                "PASSWORD": "s3cret",
                "HOST": "dbhost",
                "PORT": "6543",
            },
        )
        self.assertIn("assign-monthly-mystery-visits", cfg["BEAT"])

    def test_postgres_without_password_refuses_to_start(self):
        result = load_settings(DB_ENGINE="postgres")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("POSTGRES_PASSWORD", result.stderr)
