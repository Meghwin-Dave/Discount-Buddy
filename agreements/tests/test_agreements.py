"""Online contract signing (test checklist in section 9 of the brief)."""
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.core import mail
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from agreements import billing
from agreements.models import AgreementAcceptance, AgreementVersion, add_months, sha256_text
from agreements.rendering import PLACEHOLDER_RE, acceptance_values, blank_agreement_html, fill_template, key_terms
from agreements.services import approve, reject
from core.tests.factories import make_merchant, make_restaurant
from users.models import RegistrationOTP

API = "/merchant/api/agreements/"
FAKE_PDF = b"%PDF-1.7 fake"


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", SUPPORT_WHATSAPP="07000 000000")
class AgreementFlowTests(TestCase):
    def setUp(self):
        from django.core.cache import cache

        cache.clear()  # OTP throttles are cached per email
        self.version = AgreementVersion.current()
        self.user, merchant = make_merchant()
        self.restaurant = make_restaurant(merchant, verified=False)
        self.client = APIClient(HTTP_USER_AGENT="DiscountBuddy/2.0 test", HTTP_X_FORWARDED_FOR="203.0.113.7, 10.0.0.1")
        self.client.force_authenticate(self.user)

    # ---------------------------------------------------------------- helpers
    def _send_otp(self, agreed=True):
        with mock.patch("users.otp.send_otp_email"):
            return self.client.post(API + "send-otp", {"restaurant_id": self.restaurant.pk, "agreed": agreed}, format="json")

    def _code(self):
        return RegistrationOTP.objects.filter(email=self.user.email, is_verified=False).latest("created_at").otp_code

    def _accept(self, **overrides):
        body = {
            "restaurant_id": self.restaurant.pk, "agreed": True, "otp": self._code(),
            "version": self.version.version, "document_sha256": self.version.sha256,
        }
        body.update(overrides)
        return self.client.post(API + "accept", body, format="json")

    def _accepted(self):
        self._send_otp()
        res = self._accept()
        self.assertEqual(res.status_code, 201, res.data)
        return AgreementAcceptance.objects.get(pk=res.data["acceptance_id"])

    # ---------------------------------------------------------------- tests
    def test_v2_loaded_and_hash_matches_text(self):
        self.assertEqual(self.version.version, "2.0")
        self.assertEqual(self.version.sha256, sha256_text(self.version.body_html))
        current = self.client.get(API + "current", {"restaurant_id": self.restaurant.pk}).data
        self.assertEqual(current["title"], "DiscountBuddy Restaurant Partner Agreement (v2.0)")
        self.assertEqual(current["document_sha256"], self.version.sha256)
        self.assertEqual(len(current["key_terms"]), 8)
        self.assertEqual(current["key_terms"][0]["label"], "Fees now")
        self.assertTrue(current["checkbox_text"].startswith("I have read and agree to the DiscountBuddy Restaurant Partner Agreement (v2.0)"))
        self.assertEqual(current["restaurant"]["status"], "none")

    def test_read_page_has_no_raw_placeholders(self):
        res = self.client.get(API + f"read/{self.version.version}")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res["X-Document-SHA256"], self.version.sha256)
        self.assertIn("16. GENERAL", res.content.decode())
        self.assertIsNone(PLACEHOLDER_RE.search(res.content.decode()))

    def test_server_rejects_without_tick(self):
        self.assertEqual(self._send_otp(agreed=False).status_code, 400)
        self._send_otp()
        self.assertEqual(self._accept(agreed=False).status_code, 400)
        self.assertFalse(AgreementAcceptance.objects.exists())

    def test_server_rejects_without_verified_otp(self):
        self._send_otp()
        res = self._accept(otp="0000" if self._code() != "0000" else "1111")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data["code"], "otp_invalid")
        RegistrationOTP.objects.filter(email=self.user.email).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self._accept().status_code, 400)
        self.assertFalse(AgreementAcceptance.objects.exists())

    def test_stale_version_is_rejected(self):
        self._send_otp()
        self.assertEqual(self._accept(document_sha256="0" * 64).status_code, 409)

    def test_pending_record_with_full_snapshot(self):
        acceptance = self._accepted()
        self.assertEqual(acceptance.status, AgreementAcceptance.STATUS_PENDING)
        self.assertEqual(acceptance.restaurant_name, "Example Kitchen")
        self.assertEqual(acceptance.restaurant_address, "1 Example Road, Harrow, HA1 1AA")
        self.assertEqual(acceptance.restaurant_mobile, "07123 456789")
        self.assertEqual(acceptance.restaurant_email, self.user.email)
        self.assertEqual(acceptance.accepted_by_name, "Priya Shah")
        self.assertEqual(acceptance.otp_channel, "email")
        self.assertIsNotNone(acceptance.otp_verified_at)
        self.assertEqual(acceptance.ip_address, "203.0.113.7")
        self.assertEqual(acceptance.user_agent, "DiscountBuddy/2.0 test")
        self.assertEqual(acceptance.document_sha256, self.version.sha256)
        # Accepting twice doesn't create a second record.
        self._send_otp()
        self.assertEqual(self._accept().status_code, 200)
        self.assertEqual(AgreementAcceptance.objects.count(), 1)

    @mock.patch("agreements.tasks.render_pdf", return_value=FAKE_PDF)
    def test_approve_sends_pdf_with_bcc(self, render):
        acceptance = self._accepted()
        with self.captureOnCommitCallbacks(execute=True):
            approve(acceptance, self.user)
        acceptance.refresh_from_db()
        self.assertEqual(acceptance.status, AgreementAcceptance.STATUS_APPROVED)
        self.assertIsNotNone(acceptance.emailed_at)
        self.assertTrue(acceptance.pdf.name.endswith(".pdf"))
        self.assertEqual(len(mail.outbox), 1)
        msg = mail.outbox[0]
        self.assertEqual(msg.subject, "Your DiscountBuddy Partner Agreement (v2.0)")
        self.assertEqual(msg.to, [self.user.email])
        self.assertEqual(msg.bcc, ["discountbuddy@markitupgroup.com"])
        self.assertEqual(msg.attachments[0][1], FAKE_PDF)
        self.assertIn("Hi Priya Shah,", msg.body)
        self.assertIn("WhatsApp us on 07000 000000", msg.body)
        self.assertNotIn("List-Unsubscribe", msg.extra_headers)
        # The HTML handed to the PDF renderer is fully filled in.
        filled = render.call_args[0][0]
        self.assertIsNone(PLACEHOLDER_RE.search(filled))
        for value in ("Example Kitchen", "1 Example Road, Harrow, HA1 1AA", "07123 456789", self.user.email,
                      str(acceptance.id), acceptance.document_sha256, "(UK time)"):
            self.assertIn(value, filled)
        acceptance.pdf.delete(save=False)

    @mock.patch("agreements.tasks.render_pdf", side_effect=OSError("no pango"))
    @mock.patch("agreements.tasks._alert_admin")
    def test_pdf_failure_keeps_approval_and_alerts(self, alert, render):
        acceptance = self._accepted()
        with self.captureOnCommitCallbacks(execute=True):
            approve(acceptance, self.user)
        acceptance.refresh_from_db()
        self.assertEqual(acceptance.status, AgreementAcceptance.STATUS_APPROVED)
        self.assertIsNone(acceptance.emailed_at)
        self.assertIn("no pango", acceptance.delivery_error)
        alert.assert_called_once()

    def test_reject_sends_nothing(self):
        acceptance = self._accepted()
        with self.captureOnCommitCallbacks(execute=True):
            reject(acceptance, self.user)
        acceptance.refresh_from_db()
        self.assertEqual(acceptance.status, AgreementAcceptance.STATUS_REJECTED)
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(acceptance.pdf)

    def test_read_only_and_never_deleted(self):
        acceptance = self._accepted()
        acceptance.restaurant_name = "Changed"
        with self.assertRaises(ValidationError):
            acceptance.save()
        acceptance.refresh_from_db()
        acceptance.activation_date = date.today()  # allowed
        acceptance.save()
        with self.assertRaises(ValidationError):
            acceptance.delete()
        with self.assertRaises(ValidationError):
            AgreementAcceptance.objects.all().delete()
        self.assertEqual(AgreementAcceptance.objects.count(), 1)


class RenderingTests(TestCase):
    def test_missing_values_say_not_provided(self):
        html = fill_template("<p>{{restaurant_name}} / {{restaurant_mobile}} / {{ unknown }}</p>", {"restaurant_name": "A & B"})
        self.assertEqual(html, "<p>A &amp; B / Not provided / Not provided</p>")

    def test_blank_agreement_shows_labels(self):
        html = blank_agreement_html(AgreementVersion.current())
        self.assertIn("[Your restaurant name]", html)
        self.assertIsNone(PLACEHOLDER_RE.search(html))

    def test_key_terms_from_document(self):
        terms = key_terms(AgreementVersion.current())
        self.assertEqual(terms[-1]["label"], "Your main promise")


class BusinessRuleTests(TestCase):
    def _acceptance(self, restaurant, user, **kw):
        version = AgreementVersion.current()
        return AgreementAcceptance.objects.create(
            restaurant=restaurant, user=user, version=version, method=AgreementAcceptance.METHOD_PAPER,
            status=AgreementAcceptance.STATUS_APPROVED, restaurant_name=restaurant.name, restaurant_address="x",
            restaurant_email="r@example.test", accepted_by_name="X", accepted_at=timezone.now(),
            document_sha256=version.sha256, **kw,
        )

    @override_settings(AGREEMENT_FOUNDING_PARTNER_CAP=3)
    def test_founding_partner_cap(self):
        user, merchant = make_merchant()
        for i in range(3):
            self._acceptance(make_restaurant(merchant, name=f"R{i}"), user, is_founding_partner=True)
        with self.assertRaises(ValidationError):
            self._acceptance(make_restaurant(merchant, name="R4"), user, is_founding_partner=True)

    def test_paper_acceptance_upload(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        user, merchant = make_merchant()
        acc = self._acceptance(make_restaurant(merchant), user, pdf=SimpleUploadedFile("signed.pdf", FAKE_PDF))
        self.assertTrue(acc.pdf.name.startswith("agreements/"))
        acc.pdf.delete(save=False)

    @override_settings(VAT_REGISTERED=False)
    def test_early_exit_never_exceeds_cap(self):
        for months in range(0, 8):
            net, vat, total = billing.early_exit_amounts(months)
            self.assertLessEqual(net, Decimal("200"))
        self.assertEqual(billing.early_exit_amounts(6), (Decimal("200.00"), Decimal("0.00"), Decimal("200.00")))
        self.assertEqual(billing.early_exit_amounts(3)[0], Decimal("150.00"))

    @override_settings(VAT_REGISTERED=True, VAT_RATE_PERCENT=20)
    def test_early_exit_vat_on_top_of_cap(self):
        self.assertEqual(billing.early_exit_amounts(6), (Decimal("200.00"), Decimal("40.00"), Decimal("240.00")))

    def test_months_paid_and_commitment_end(self):
        acc = mock.Mock(paid_start_date=date(2027, 3, 15))
        self.assertEqual(billing.months_paid_so_far(acc, date(2027, 3, 1)), 0)
        self.assertEqual(billing.months_paid_so_far(acc, date(2027, 3, 15)), 1)
        self.assertEqual(billing.months_paid_so_far(acc, date(2027, 5, 20)), 3)
        self.assertEqual(billing.months_paid_so_far(acc, date(2028, 1, 1)), 6)
        self.assertEqual(add_months(date(2027, 8, 31), 6), date(2028, 2, 29))


# --------------------------------------------------------------------------- review fixes
@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class ReviewFixTests(AgreementFlowTests):
    """Regression tests for issues found in the pre-release review."""

    def test_merchant_can_still_delete_account_after_accepting(self):
        acc = self._accepted()
        self.user.delete()  # must not raise ProtectedError
        acc.refresh_from_db()
        self.assertIsNone(acc.user_id)
        self.assertEqual(acc.accepted_by_name, "Priya Shah")  # snapshot kept

    def test_deleted_restaurant_not_counted_as_live(self):
        acc = self._accepted()
        self.restaurant.delete()
        acc.refresh_from_db()
        self.assertIsNone(acc.restaurant_id)
        self.assertFalse(AgreementAcceptance.objects.live().filter(pk=acc.pk).exists())

    def test_approved_partner_accepting_new_version_stays_approved(self):
        acc = self._accepted()
        approve(acc, None, send_copy=False)
        new_version = AgreementVersion.objects.create(
            version="2.1", title=self.version.title, body_html=self.version.body_html + "<!-- 2.1 -->",
            published_at=timezone.now(), is_current=True,
        )
        self.version = new_version
        self._send_otp()
        with mock.patch("agreements.tasks.send_agreement_copy.delay"):
            res = self._accept()
        self.assertEqual(res.status_code, 201, res.data)
        new = AgreementAcceptance.objects.get(pk=res.data["acceptance_id"])
        self.assertEqual(new.status, AgreementAcceptance.STATUS_APPROVED)
        acc.refresh_from_db()
        self.assertEqual(acc.superseded_by_id, new.pk)

    def test_wrong_code_five_times_kills_the_code(self):
        self._send_otp()
        good = self._code()
        bad = "0000" if good != "0000" else "1111"
        for _ in range(5):
            res = self._accept(otp=bad, email=f"spoof{_}@example.test")
            self.assertEqual(res.status_code, 400)
        res = self._accept(otp=good)
        self.assertEqual(res.status_code, 400)  # code expired after 5 wrong tries
        self.assertFalse(AgreementAcceptance.objects.filter(restaurant=self.restaurant).exists())

    def test_spoofed_email_does_not_reset_verify_throttle(self):
        self._send_otp()
        codes = []
        for i in range(12):
            codes.append(self._accept(otp="9999", email=f"x{i}@example.test").status_code)
        self.assertIn(429, codes)


class EarlyExitDefaultsTests(TestCase):
    def test_no_charge_in_free_period_or_after_commitment(self):
        free = mock.Mock(paid_start_date=None, commitment_end_date=None)
        self.assertEqual(billing.early_exit_months_unpaid(free, date(2027, 1, 1)), 0)
        future = mock.Mock(paid_start_date=date(2027, 6, 1), commitment_end_date=date(2027, 12, 1))
        self.assertEqual(billing.early_exit_months_unpaid(future, date(2027, 1, 1)), 0)
        self.assertEqual(billing.early_exit_months_unpaid(future, date(2027, 7, 15)), 4)
        self.assertEqual(billing.early_exit_months_unpaid(future, date(2028, 1, 1)), 0)
