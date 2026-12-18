"""Marketing consent (email spec section 4, acceptance criteria 1 and 2)."""
from django.core import mail
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from core.tests.factories import make_diner
from emails.models import EmailLog
from emails.services import consented_diners
from users.models import RegistrationOTP, UserProfile


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class SignupConsentTests(TestCase):
    def _register(self, email, **extra):
        from datetime import timedelta
        from django.utils import timezone

        RegistrationOTP.objects.create(
            email=email, otp_code="1234", is_verified=True, verified_at=timezone.now(),
            expires_at=timezone.now() + timedelta(minutes=10),
        )
        with self.captureOnCommitCallbacks(execute=True):
            return APIClient().post(
                "/user/api/users/register/complete",
                {"email": email, "otp": "1234", "password": "secret-pass-1", **extra},
                format="json",
            )

    def test_default_is_false(self):
        field = UserProfile._meta.get_field("marketing_opt_in")
        self.assertFalse(field.default)

    def test_unticked_box_gets_no_marketing_email(self):
        res = self._register("a@example.test")
        self.assertEqual(res.status_code, 201, res.data)
        profile = UserProfile.objects.get(user__email="a@example.test")
        self.assertFalse(profile.marketing_opt_in)
        self.assertIsNone(profile.marketing_consent_at)
        self.assertFalse(EmailLog.objects.filter(email_type=EmailLog.TYPE_WELCOME).exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_explicit_untick_answers_the_prompt(self):
        res = self._register("u@example.test", marketing_opt_in=False)
        self.assertEqual(res.status_code, 201, res.data)
        self.assertFalse(res.data["profile"]["has_marketing_consent"])
        self.assertFalse(res.data["profile"]["show_marketing_prompt"])

    def test_old_app_without_box_still_gets_prompt(self):
        res = self._register("old@example.test")
        self.assertTrue(res.data["profile"]["show_marketing_prompt"])

    def test_settings_opt_out_also_answers_prompt(self):
        user = make_diner("s@example.test")
        client = APIClient()
        client.force_authenticate(user)
        res = client.post("/user/api/users/marketing-consent", {"opt_in": False, "source": "settings_toggle"}, format="json")
        self.assertFalse(res.data["profile"]["show_marketing_prompt"])

    def test_ticked_box_records_consent_and_sends_welcome(self):
        res = self._register("b@example.test", marketing_opt_in=True)
        self.assertEqual(res.status_code, 201, res.data)
        self.assertTrue(res.data["profile"]["has_marketing_consent"])
        self.assertFalse(res.data["profile"]["show_marketing_prompt"])
        profile = UserProfile.objects.get(user__email="b@example.test")
        self.assertTrue(profile.has_marketing_consent)
        self.assertEqual(profile.marketing_consent_source, "signup_checkbox")
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Welcome", mail.outbox[0].subject)
        self.assertIn("List-Unsubscribe", mail.outbox[0].extra_headers)
        self.assertEqual(mail.outbox[0].extra_headers["List-Unsubscribe-Post"], "List-Unsubscribe=One-Click")
        self.assertTrue(EmailLog.objects.filter(email_type=EmailLog.TYPE_WELCOME, status="sent").exists())

    def test_legacy_opt_in_without_timestamp_is_not_consent(self):
        legacy = make_diner("legacy@example.test", legacy_opt_in=True)
        ok = make_diner("ok@example.test", consented=True)
        self.assertFalse(legacy.profile.has_marketing_consent)
        self.assertEqual(list(consented_diners()), [ok])


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class InAppConsentTests(TestCase):
    def setUp(self):
        self.user = make_diner("p@example.test", legacy_opt_in=True)
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_prompt_shown_once_then_never_again(self):
        me = self.client.get("/user/api/users/me").data
        self.assertTrue(me["profile"]["show_marketing_prompt"])
        res = self.client.post("/user/api/users/marketing-consent", {"opt_in": False, "source": "in_app_prompt"}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.data["profile"]["show_marketing_prompt"])
        self.assertFalse(res.data["profile"]["marketing_opt_in"])
        self.assertEqual(len(mail.outbox), 0)

    def test_prompt_yes_gives_consent_and_welcome(self):
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post("/user/api/users/marketing-consent", {"opt_in": True, "source": "in_app_prompt"}, format="json")
        self.assertTrue(res.data["profile"]["has_marketing_consent"])
        self.assertEqual(res.data["profile"]["marketing_consent_source"], "in_app_prompt")
        self.assertEqual(len(mail.outbox), 1)
        # Welcome is sent only once even if consent is given again later.
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post("/user/api/users/marketing-consent", {"opt_in": False, "source": "settings_toggle"}, format="json")
            self.client.post("/user/api/users/marketing-consent", {"opt_in": True, "source": "settings_toggle"}, format="json")
        self.assertEqual(len(mail.outbox), 1)

    def test_settings_toggle_via_patch_me(self):
        res = self.client.patch("/user/api/users/me", {"marketing_opt_in": True}, format="json")
        self.assertEqual(res.status_code, 200)
        self.user.profile.refresh_from_db()
        self.assertTrue(self.user.profile.has_marketing_consent)
        self.assertEqual(self.user.profile.marketing_consent_source, "settings_toggle")

    def test_profile_consent_fields_not_writable_directly(self):
        self.client.patch("/user/api/users/me", {"marketing_consent_source": "made_up"}, format="json")
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.marketing_consent_source, "")
