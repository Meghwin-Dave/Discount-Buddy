"""
Celery tasks for the email system. Every task is idempotent: it checks EmailLog
so running it twice in the same period sends nothing extra.
"""
import logging
import time
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import reports
from .models import EmailCampaign, EmailLog
from .services import (
    CATEGORY_MARKETING,
    CATEGORY_OWNER_SERVICE,
    OutgoingEmail,
    already_sent,
    consented_diners,
    first_name_for,
    owner_email_for,
    owner_restaurants,
    owner_user_for,
    restaurants_without_live_deal,
    send_email,
)

logger = logging.getLogger(__name__)

TASK_RETRY = dict(autoretry_for=(Exception,), retry_backoff=10, retry_backoff_max=300, max_retries=3)


# --------------------------------------------------------------------------- diners
@shared_task(**TASK_RETRY)
def send_welcome_email(user_id: int):
    """Welcome email, sent once, when a diner first gives marketing consent."""
    from django.contrib.auth import get_user_model

    user = get_user_model().objects.select_related("profile").filter(pk=user_id).first()
    if user is None or not hasattr(user, "profile") or not user.profile.has_marketing_consent:
        return "no-consent"
    if EmailLog.objects.filter(
        user=user, email_type=EmailLog.TYPE_WELCOME, status__in=EmailLog.DELIVERED_STATUSES
    ).exists():
        return "already-sent"
    log = send_email(
        OutgoingEmail(
            to_email=user.email,
            email_type=EmailLog.TYPE_WELCOME,
            subject="Welcome to DiscountBuddy: here's how to claim your first deal",
            template="emails/welcome",
            context={"first_name": first_name_for(user)},
            category=CATEGORY_MARKETING,
            user=user,
        )
    )
    return log.status


# Bulk sends can outlast the global 30-minute Celery limit once the list grows.
BULK_LIMITS = dict(time_limit=6 * 60 * 60, soft_time_limit=6 * 60 * 60 - 120)


@shared_task(**BULK_LIMITS)
def send_weekly_diner_digest():
    """Thursday 17:00. Max one per diner per week; nothing at all if there is nothing new."""
    content = reports.digest_content()
    if not content["new_restaurants"] and not content["live_deals"]:
        logger.info("Weekly digest skipped: no new restaurants and no live deals")
        return 0

    since = reports.week_start()
    sent = 0
    for user in consented_diners().iterator(chunk_size=500):
        if already_sent(EmailLog.TYPE_WEEKLY_DIGEST, since=since, user=user):
            continue
        log = send_email(
            OutgoingEmail(
                to_email=user.email,
                email_type=EmailLog.TYPE_WEEKLY_DIGEST,
                subject="New this week on DiscountBuddy",
                template="emails/weekly_digest",
                context={"first_name": first_name_for(user), **content},
                category=CATEGORY_MARKETING,
                user=user,
            )
        )
        sent += log.status == EmailLog.STATUS_SENT
    return sent


# --------------------------------------------------------------------------- owners
@shared_task(**BULK_LIMITS)
def send_no_deal_reminders():
    """
    Daily 15:30. One reminder per restaurant per 7 days, at most 4 in a row with
    no new deal; after that the restaurant is listed in admin for a phone call.
    """
    now = timezone.now()
    gap = timedelta(days=reports.NO_DEAL_REMINDER_GAP_DAYS)
    sent = 0
    for restaurant in restaurants_without_live_deal(now=now):
        if restaurant.last_no_deal_reminder_at and restaurant.last_no_deal_reminder_at > now - gap:
            continue
        if already_sent(EmailLog.TYPE_NO_DEAL_REMINDER, since=now - gap, restaurant=restaurant):
            continue  # belt and braces if last_no_deal_reminder_at was edited
        count = reports.reminders_since_last_deal(restaurant)
        if count >= reports.NO_DEAL_REMINDER_MAX:
            logger.info("No-deal reminders exhausted for restaurant %s (%s): needs a call", restaurant.pk, restaurant)
            continue
        log = send_email(
            OutgoingEmail(
                to_email=owner_email_for(restaurant),
                email_type=EmailLog.TYPE_NO_DEAL_REMINDER,
                subject=f"{restaurant.name}: diners can't see a deal yet",
                template="emails/no_deal_reminder",
                context={"restaurant_name": restaurant.name, "first_name": first_name_for(owner_user_for(restaurant))},
                category=CATEGORY_OWNER_SERVICE,
                user=owner_user_for(restaurant),
                restaurant=restaurant,
            )
        )
        if log.status == EmailLog.STATUS_SENT:
            restaurant.last_no_deal_reminder_at = now
            restaurant.save(update_fields=["last_no_deal_reminder_at", "updated_at"])
            sent += 1
            if count + 1 >= reports.NO_DEAL_REMINDER_MAX:
                logger.warning(
                    "Restaurant %s (%s) has had %s no-deal reminders without creating a deal",
                    restaurant.pk, restaurant, count + 1,
                )
    return sent


@shared_task(**BULK_LIMITS)
def send_weekly_owner_reports():
    """Monday 10:00: last Monday-Sunday's numbers for each restaurant."""
    start, end = reports.previous_week_range()
    sent = 0
    for restaurant in owner_restaurants():
        if already_sent(EmailLog.TYPE_WEEKLY_OWNER_REPORT, since=end, restaurant=restaurant):
            continue
        data = reports.owner_report(restaurant, start, end)
        log = send_email(
            OutgoingEmail(
                to_email=owner_email_for(restaurant),
                email_type=EmailLog.TYPE_WEEKLY_OWNER_REPORT,
                subject=f"{restaurant.name}: your DiscountBuddy week",
                template="emails/weekly_owner_report",
                context={
                    "restaurant_name": restaurant.name,
                    "first_name": first_name_for(owner_user_for(restaurant)),
                    **data,
                },
                category=CATEGORY_OWNER_SERVICE,
                user=owner_user_for(restaurant),
                restaurant=restaurant,
            )
        )
        sent += log.status == EmailLog.STATUS_SENT
    return sent


# --------------------------------------------------------------------------- campaigns
def campaign_recipients(campaign: EmailCampaign):
    """
    Yield (email, user, restaurant, merge_fields) for a campaign audience.
    Diner audiences are filtered to consented + not suppressed; owner audiences
    to owner_emails_enabled (suppression is checked again at send time).
    """
    if campaign.audience == EmailCampaign.AUDIENCE_DINERS_ALL_OPTED_IN:
        for user in consented_diners().iterator(chunk_size=500):
            yield user.email, user, None, {"first_name": first_name_for(user), "restaurant_name": "there"}
    elif campaign.audience == EmailCampaign.AUDIENCE_DINERS_BY_CITY:
        if campaign.city_id is None:
            return
        for user in consented_diners(city=campaign.city).iterator(chunk_size=500):
            yield user.email, user, None, {"first_name": first_name_for(user), "restaurant_name": "there"}
    else:
        qs = (
            restaurants_without_live_deal()
            if campaign.audience == EmailCampaign.AUDIENCE_RESTAURANTS_NO_LIVE_DEAL
            else owner_restaurants()
        )
        seen = set()
        for restaurant in qs:
            email = owner_email_for(restaurant)
            if not email or email.lower() in seen:
                continue
            seen.add(email.lower())
            owner = owner_user_for(restaurant)
            yield email, owner, restaurant, {
                "first_name": first_name_for(owner),
                "restaurant_name": restaurant.name or "there",
            }


def _campaign_message(campaign, to_email, user, restaurant, merge, *, test=False):
    from .rendering import render_campaign_body

    category = CATEGORY_MARKETING if campaign.is_diner_audience else CATEGORY_OWNER_SERVICE
    return OutgoingEmail(
        to_email=to_email,
        email_type=EmailLog.TYPE_CAMPAIGN_TEST if test else EmailLog.TYPE_CAMPAIGN,
        subject=("[TEST] " if test else "") + campaign.subject,
        template="emails/campaign",
        context={
            "body_html": render_campaign_body(campaign.body_markdown, merge),
            "body_text": render_campaign_body(campaign.body_markdown, merge, as_text=True),
            "preheader": campaign.preheader,
            "is_owner_email": not campaign.is_diner_audience,
        },
        category=category,
        user=user,
        restaurant=restaurant,
        campaign=campaign,
    )


@shared_task
def send_campaign_test(campaign_id: str):
    """'Send test to me': ONLY ever goes to campaign.test_sent_to."""
    campaign = EmailCampaign.objects.get(pk=campaign_id)
    if not campaign.test_sent_to:
        raise ValueError("Campaign has no test address")
    merge = {"first_name": "there", "restaurant_name": "there"}
    log = send_email(_campaign_message(campaign, campaign.test_sent_to, None, None, merge, test=True))
    campaign.test_sent_at = timezone.now()
    campaign.save(update_fields=["test_sent_at", "updated_at"])
    return log.status


@shared_task(acks_late=True, **BULK_LIMITS)
def send_email_campaign_task(campaign_id: str):
    """Send a campaign in batches, updating status and counts. Safe to re-run."""
    with transaction.atomic():
        campaign = EmailCampaign.objects.select_for_update().get(pk=campaign_id)
        if campaign.status not in (EmailCampaign.STATUS_QUEUED, EmailCampaign.STATUS_SENDING):
            return f"skipped ({campaign.status})"
        campaign.status = EmailCampaign.STATUS_SENDING
        campaign.error_message = ""
        campaign.save(update_fields=["status", "error_message", "updated_at"])

    batch = max(1, settings.EMAIL_CAMPAIGN_BATCH_SIZE)
    pause = settings.EMAIL_BATCH_PAUSE_SECONDS
    # Re-runs (e.g. worker restart) skip anyone this campaign already reached.
    already = set(
        email.lower()
        for email in EmailLog.objects.filter(
            campaign=campaign, email_type=EmailLog.TYPE_CAMPAIGN, status__in=EmailLog.DELIVERED_STATUSES
        ).values_list("to_email", flat=True)
    )
    recipients = sent = done = 0
    try:
        for to_email, user, restaurant, merge in campaign_recipients(campaign):
            recipients += 1
            if to_email.lower() in already:
                sent += 1
                continue
            log = send_email(_campaign_message(campaign, to_email, user, restaurant, merge))
            sent += log.status == EmailLog.STATUS_SENT
            done += 1
            if done % batch == 0:
                EmailCampaign.objects.filter(pk=campaign.pk).update(
                    recipient_count=recipients, sent_count=sent, updated_at=timezone.now()
                )
                if pause:
                    time.sleep(pause)
    except Exception as exc:
        logger.exception("Email campaign %s failed", campaign_id)
        EmailCampaign.objects.filter(pk=campaign.pk).update(
            status=EmailCampaign.STATUS_FAILED,
            recipient_count=recipients,
            sent_count=sent,
            error_message=str(exc)[:2000],
            updated_at=timezone.now(),
        )
        return "failed"

    EmailCampaign.objects.filter(pk=campaign.pk).update(
        status=EmailCampaign.STATUS_SENT, recipient_count=recipients, sent_count=sent, updated_at=timezone.now()
    )
    return sent


@shared_task
def send_due_email_campaigns():
    """Every minute: queue scheduled campaigns whose time has come."""
    now = timezone.now()
    with transaction.atomic():
        due = list(
            EmailCampaign.objects.select_for_update().filter(
                status=EmailCampaign.STATUS_SCHEDULED, scheduled_at__lte=now
            )
        )
        for campaign in due:
            campaign.status = EmailCampaign.STATUS_QUEUED
            campaign.save(update_fields=["status", "updated_at"])
    for campaign in due:
        transaction.on_commit(lambda cid=str(campaign.pk): send_email_campaign_task.delay(cid))
    return len(due)
