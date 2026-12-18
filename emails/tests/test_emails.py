"""Email system (acceptance criteria 2-8 and 10 of the email spec)."""
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from core.tests.factories import make_deal, make_diner, make_merchant, make_restaurant
from emails import reports, tasks
from emails.models import EmailCampaign, EmailLog, EmailSuppression
from emails.services import (
    consented_diners,
    make_unsubscribe_token,
    restaurants_without_live_deal,
    unsubscribe_url,
)
from restaurants.models import Booking, DealUse

LOCMEM = override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", EMAIL_BATCH_PAUSE_SECONDS=0)


@LOCMEM
class AudienceTests(TestCase):
    def test_consent_and_suppression_filter(self):
        ok = make_diner("ok@example.test", consented=True)
        make_diner("legacy@example.test", legacy_opt_in=True)
        make_diner("no@example.test")
        gone = make_diner("gone@example.test", consented=True)
        EmailSuppression.suppress(gone.email, EmailSuppression.SCOPE_MARKETING, EmailSuppression.REASON_UNSUBSCRIBE)
        self.assertEqual(list(consented_diners()), [ok])

    def test_owner_service_suppression_does_not_block_marketing(self):
        user = make_diner("both@example.test", consented=True)
        EmailSuppression.suppress(user.email, EmailSuppression.SCOPE_OWNER_SERVICE, EmailSuppression.REASON_UNSUBSCRIBE)
        self.assertEqual(list(consented_diners()), [user])

    def test_no_live_deal_queryset(self):
        _, m = make_merchant()
        quiet = make_restaurant(m, name="Quiet")
        live = make_restaurant(m, name="Live")
        make_deal(live)
        recent = make_restaurant(m, name="Recent")
        make_deal(recent, start_date=timezone.now() - timedelta(days=10), end_date=timezone.now() - timedelta(days=2))
        make_restaurant(m, name="Brand new", days_old=2)
        make_restaurant(m, name="Opted out", owner_emails_enabled=False)
        make_restaurant(m, name="Unverified", verified=False)
        self.assertEqual(list(restaurants_without_live_deal()), [quiet])


@LOCMEM
class NoDealReminderTests(TestCase):
    def setUp(self):
        self.owner, merchant = make_merchant()
        self.restaurant = make_restaurant(merchant)

    def test_one_per_seven_days_and_idempotent(self):
        self.assertEqual(tasks.send_no_deal_reminders(), 1)
        self.assertEqual(tasks.send_no_deal_reminders(), 0)  # same day: nothing extra
        self.assertEqual(len(mail.outbox), 1)
        msg = mail.outbox[0]
        self.assertEqual(msg.to, [self.owner.email])  # falls back to merchant email
        self.assertIn("can't see a deal yet", msg.body)
        self.assertIn("List-Unsubscribe", msg.extra_headers)

    def test_stops_after_four(self):
        for week in range(6):
            with mock.patch("django.utils.timezone.now", return_value=timezone.now() + timedelta(days=7 * week + 1)):
                tasks.send_no_deal_reminders()
        self.assertEqual(
            EmailLog.objects.filter(email_type=EmailLog.TYPE_NO_DEAL_REMINDER, restaurant=self.restaurant).count(), 4
        )

    def test_owner_unsubscribe_stops_it(self):
        token = make_unsubscribe_token(self.owner.email, EmailSuppression.SCOPE_OWNER_SERVICE)
        self.client.post(f"/email/unsubscribe/{token}/")
        self.restaurant.refresh_from_db()
        self.assertFalse(self.restaurant.owner_emails_enabled)
        self.assertEqual(tasks.send_no_deal_reminders(), 0)


@LOCMEM
class WeeklyOwnerReportTests(TestCase):
    def test_numbers_match_database(self):
        owner, merchant = make_merchant()
        restaurant = make_restaurant(merchant)
        deal = make_deal(restaurant)
        start, end = reports.previous_week_range()
        mid = start + timedelta(days=2)
        returning = make_diner("r@example.test")
        new = make_diner("n@example.test")
        # Returning diner redeemed here before last week.
        DealUse.objects.create(user=returning, deal=deal, restaurant=restaurant, is_redeemed=True, redeemed_at=start - timedelta(days=3))
        DealUse.objects.create(user=returning, deal=deal, restaurant=restaurant, is_redeemed=True, redeemed_at=mid)
        DealUse.objects.create(user=new, deal=deal, restaurant=restaurant, is_redeemed=True, redeemed_at=mid)
        DealUse.objects.create(user=new, deal=deal, restaurant=restaurant, is_redeemed=False)  # claimed only
        DealUse.objects.create(user=new, deal=deal, restaurant=restaurant, is_redeemed=True, redeemed_at=end + timedelta(hours=1))
        b = Booking.objects.create(user=new, restaurant=restaurant, booking_date=end + timedelta(days=1))
        Booking.objects.filter(pk=b.pk).update(created_at=mid)

        data = reports.owner_report(restaurant, start, end)
        self.assertEqual(data["redemptions"], 2)
        self.assertEqual(data["new_diners"], 1)
        self.assertEqual(data["returning_diners"], 1)
        self.assertEqual(data["bookings"], 1)
        self.assertEqual([d.pk for d in data["live_deals"]], [deal.pk])
        self.assertFalse(data["all_zero"])

        self.assertEqual(tasks.send_weekly_owner_reports(), 1)
        self.assertEqual(tasks.send_weekly_owner_reports(), 0)  # idempotent within the week
        self.assertIn("Deals redeemed: 2", mail.outbox[0].body)

    def test_all_zero_short_version(self):
        _, merchant = make_merchant()
        make_restaurant(merchant)
        tasks.send_weekly_owner_reports()
        self.assertIn("quiet week", mail.outbox[0].body)


@LOCMEM
class DigestAndWelcomeTests(TestCase):
    def test_digest_sends_nothing_when_nothing_new(self):
        make_diner("d@example.test", consented=True)
        self.assertEqual(tasks.send_weekly_diner_digest(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_digest_only_consented_and_once_per_week(self):
        _, merchant = make_merchant()
        make_deal(make_restaurant(merchant))
        ok = make_diner("d@example.test", consented=True)
        make_diner("legacy@example.test", legacy_opt_in=True)
        self.assertEqual(tasks.send_weekly_diner_digest(), 1)
        self.assertEqual(tasks.send_weekly_diner_digest(), 0)
        self.assertEqual([m.to for m in mail.outbox], [[ok.email]])

    def test_welcome_needs_consent(self):
        user = make_diner("x@example.test", legacy_opt_in=True)
        self.assertEqual(tasks.send_welcome_email(user.pk), "no-consent")
        self.assertEqual(len(mail.outbox), 0)


@LOCMEM
class UnsubscribeTests(TestCase):
    def test_get_confirm_post_unsubscribe_and_resubscribe(self):
        user = make_diner("u@example.test", consented=True)
        url = unsubscribe_url(user.email, EmailSuppression.SCOPE_MARKETING).split("discountbuddy.markitupgroup.com")[-1]
        page = self.client.get(url)
        self.assertContains(page, "Unsubscribe?")
        self.assertFalse(EmailSuppression.objects.exists())  # GET changes nothing

        self.client.post(url, data="List-Unsubscribe=One-Click", content_type="application/x-www-form-urlencoded")
        user.profile.refresh_from_db()
        self.assertFalse(user.profile.marketing_opt_in)
        self.assertTrue(EmailSuppression.blocks(user.email, EmailSuppression.SCOPE_MARKETING))
        self.assertEqual(list(consented_diners()), [])

        res = self.client.post(url, {"action": "resubscribe"})
        self.assertContains(res, "subscribed again")
        user.profile.refresh_from_db()
        self.assertTrue(user.profile.has_marketing_consent)
        self.assertEqual(user.profile.marketing_consent_source, "resubscribe_page")
        self.assertFalse(EmailSuppression.blocks(user.email, EmailSuppression.SCOPE_MARKETING))

    def test_bad_token(self):
        self.assertEqual(self.client.get("/email/unsubscribe/not-a-token/").status_code, 400)

    def test_resubscribe_never_lifts_bounce(self):
        EmailSuppression.suppress("b@example.test", EmailSuppression.SCOPE_ALL, EmailSuppression.REASON_BOUNCE)
        EmailSuppression.lift_unsubscribe("b@example.test", EmailSuppression.SCOPE_MARKETING)
        self.assertTrue(EmailSuppression.blocks("b@example.test", EmailSuppression.SCOPE_MARKETING))


@LOCMEM
class WebhookTests(TestCase):
    def test_bounce_and_complaint_suppress(self):
        from anymail.signals import AnymailTrackingEvent, tracking

        for addr, event_type in (("bounce@example.test", "bounced"), ("spam@example.test", "complained")):
            tracking.send(sender=object, event=AnymailTrackingEvent(event_type=event_type, recipient=addr, message_id="m1"), esp_name="Brevo")
            row = EmailSuppression.objects.get(email=addr)
            self.assertEqual(row.scope, EmailSuppression.SCOPE_ALL)


@LOCMEM
class CampaignTests(TestCase):
    def setUp(self):
        self.admin = make_diner("rajan@example.test")
        self.campaign = EmailCampaign.objects.create(
            created_by=self.admin, subject="Weekend deals", body_markdown="Hi {{ first_name }}! **Big** news <script>x</script>",
            audience=EmailCampaign.AUDIENCE_DINERS_ALL_OPTED_IN, test_sent_to="rajan@example.test",
        )

    def test_send_test_only_goes_to_test_address(self):
        make_diner("d1@example.test", consented=True)
        tasks.send_campaign_test(str(self.campaign.pk))
        self.assertEqual([m.to for m in mail.outbox], [["rajan@example.test"]])
        self.campaign.refresh_from_db()
        self.assertEqual(self.campaign.status, EmailCampaign.STATUS_DRAFT)

    def test_send_counts_filters_and_sanitises(self):
        make_diner("d1@example.test", consented=True, first_name="Ana")
        make_diner("d2@example.test", consented=True, first_name="")
        make_diner("legacy@example.test", legacy_opt_in=True)
        self.campaign.status = EmailCampaign.STATUS_QUEUED
        self.campaign.save()
        tasks.send_email_campaign_task(str(self.campaign.pk))
        self.campaign.refresh_from_db()
        self.assertEqual(self.campaign.status, EmailCampaign.STATUS_SENT)
        self.assertEqual((self.campaign.recipient_count, self.campaign.sent_count), (2, 2))
        html = {m.to[0]: m.alternatives[0][0] for m in mail.outbox}
        self.assertIn("Hi Ana!", html["d1@example.test"])
        self.assertIn("Hi there!", html["d2@example.test"])
        self.assertNotIn("<script>", html["d1@example.test"])
        # Running again sends nothing extra.
        self.campaign.status = EmailCampaign.STATUS_QUEUED
        self.campaign.save()
        tasks.send_email_campaign_task(str(self.campaign.pk))
        self.assertEqual(len(mail.outbox), 2)

    def test_scheduled_campaign_picked_up_once(self):
        make_diner("d1@example.test", consented=True)
        self.campaign.status = EmailCampaign.STATUS_SCHEDULED
        self.campaign.scheduled_at = timezone.now() - timedelta(minutes=1)
        self.campaign.save()
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(tasks.send_due_email_campaigns(), 1)
        self.assertEqual(tasks.send_due_email_campaigns(), 0)
        self.assertEqual(len(mail.outbox), 1)


class WebhookMountTests(TestCase):
    def test_webhook_not_mounted_without_secret(self):
        from django.conf import settings
        from django.urls import Resolver404, resolve

        if settings.ANYMAIL.get("WEBHOOK_SECRET"):
            self.skipTest("secret configured in this environment")
        with self.assertRaises(Resolver404):
            resolve("/anymail/brevo/tracking/")
