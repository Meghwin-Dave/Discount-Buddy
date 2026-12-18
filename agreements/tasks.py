"""Background jobs for the partner agreement: PDF + email after approval, and business notices."""
import logging

from celery import shared_task
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.mail import send_mail
from django.utils import timezone

from emails.models import EmailLog
from emails.services import CATEGORY_TRANSACTIONAL, OutgoingEmail, send_email

from .models import AgreementAcceptance, AgreementVersion, EarlyExitCharge
from .rendering import acceptance_values, fill_template, render_pdf, uk_date

logger = logging.getLogger(__name__)

MAX_RETRIES = 3
PAYMENT_INSTRUCTIONS_DEFAULT = "We'll email you an invoice each month with our bank details. Invoices are due within 14 days."


def _payment_instructions():
    import os

    return os.environ.get("PAID_PLAN_PAYMENT_INSTRUCTIONS") or PAYMENT_INSTRUCTIONS_DEFAULT


def _alert_admin(subject: str, message: str) -> None:
    try:
        send_mail(f"[DiscountBuddy admin] {subject}", message, settings.DEFAULT_FROM_EMAIL, [settings.AGREEMENT_COPY_BCC])
    except Exception:
        logger.exception("Could not send admin alert: %s", subject)


def build_agreement_pdf(acceptance: AgreementAcceptance) -> bytes:
    html = fill_template(acceptance.version.body_html, acceptance_values(acceptance))
    return render_pdf(html)


@shared_task(bind=True, max_retries=MAX_RETRIES)
def send_agreement_copy(self, acceptance_id: str, force: bool = False):
    """
    After approval: fill the template, make the PDF, save it, email it
    (To: restaurant_email, Bcc: discountbuddy@markitupgroup.com), set emailed_at.
    Retries with backoff; on final failure the approval stays, admin is alerted,
    and "Resend agreement" in admin can be used.
    """
    acceptance = AgreementAcceptance.objects.select_related("version").get(pk=acceptance_id)
    if acceptance.status != AgreementAcceptance.STATUS_APPROVED:
        return "not-approved"  # rejected / pending: never send anything
    if acceptance.method != AgreementAcceptance.METHOD_ONLINE:
        return "paper"
    if acceptance.emailed_at and not force:
        return "already-emailed"

    try:
        pdf_bytes = build_agreement_pdf(acceptance)
        filename = f"DiscountBuddy-Partner-Agreement-v{acceptance.version.version}-{str(acceptance.id)[:8]}.pdf"
        acceptance.pdf.save(filename, ContentFile(pdf_bytes), save=False)
        AgreementAcceptance.objects.filter(pk=acceptance.pk).update(pdf=acceptance.pdf.name, delivery_error="")

        values = acceptance_values(acceptance)
        log = send_email(
            OutgoingEmail(
                to_email=acceptance.restaurant_email,
                email_type=EmailLog.TYPE_AGREEMENT_COPY,
                subject=f"Your DiscountBuddy Partner Agreement (v{acceptance.version.version})",
                template="emails/agreement_copy",
                context=values,
                category=CATEGORY_TRANSACTIONAL,
                user=acceptance.user,
                restaurant=acceptance.restaurant,
                bcc=[settings.AGREEMENT_COPY_BCC],
                attachments=[(filename, pdf_bytes, "application/pdf")],
            )
        )
        if log.status != EmailLog.STATUS_SENT:
            raise RuntimeError(f"Email not sent ({log.status}): {log.error}")
    except Exception as exc:
        if self.request.retries < MAX_RETRIES and not self.request.is_eager:
            raise self.retry(exc=exc, countdown=60 * (2 ** self.request.retries))
        error = f"{type(exc).__name__}: {exc}"[:2000]
        AgreementAcceptance.objects.filter(pk=acceptance.pk).update(delivery_error=error)
        logger.exception("Agreement copy failed for %s", acceptance_id)
        _alert_admin(
            f"Agreement PDF/email failed for {acceptance.restaurant_name}",
            f"Acceptance {acceptance.id} is approved, but the signed copy could not be sent.\n\n{error}\n\n"
            "Fix the problem, then use “Resend agreement” on the acceptance record in Django admin.",
        )
        return "failed"

    AgreementAcceptance.objects.filter(pk=acceptance.pk).update(emailed_at=timezone.now())
    return "sent"


def _notice(acceptance, email_type, subject, template, extra=None):
    return send_email(
        OutgoingEmail(
            to_email=acceptance.restaurant_email,
            email_type=email_type,
            subject=subject,
            template=template,
            context={**acceptance_values(acceptance), **(extra or {})},
            category=CATEGORY_TRANSACTIONAL,
            user=acceptance.user,
            restaurant=acceptance.restaurant,
            bcc=[settings.AGREEMENT_COPY_BCC],
        )
    )


@shared_task(autoretry_for=(Exception,), retry_backoff=30, max_retries=3)
def send_activation_email(acceptance_id: str):
    """Clause 5.1: tell the restaurant its Activation Date."""
    acceptance = AgreementAcceptance.objects.get(pk=acceptance_id)
    if not acceptance.activation_date:
        return "no-date"
    log = _notice(
        acceptance,
        EmailLog.TYPE_AGREEMENT_NOTICE,
        f"Your DiscountBuddy listing is live from {uk_date(acceptance.activation_date)}",
        "emails/agreement_activation",
        {"activation_date": uk_date(acceptance.activation_date)},
    )
    if log.status == EmailLog.STATUS_SENT:
        AgreementAcceptance.objects.filter(pk=acceptance.pk).update(activation_emailed_at=timezone.now())
    return log.status


@shared_task(autoretry_for=(Exception,), retry_backoff=30, max_retries=3)
def send_paid_plan_notice(acceptance_id: str):
    """Clause 4.2: at least 30 days' notice of the Paid Start Date."""
    acceptance = AgreementAcceptance.objects.get(pk=acceptance_id)
    log = _notice(
        acceptance,
        EmailLog.TYPE_AGREEMENT_NOTICE,
        "DiscountBuddy paid plan: your 30-day notice",
        "emails/agreement_paid_plan",
        {
            "paid_start_date": uk_date(acceptance.paid_start_date),
            "commitment_end_date": uk_date(acceptance.commitment_end_date),
            "monthly_fee": settings.PAID_PLAN_MONTHLY_FEE_GBP,
            "vat_registered": settings.VAT_REGISTERED,
            "payment_instructions": _payment_instructions(),
        },
    )
    if log.status == EmailLog.STATUS_SENT:
        AgreementAcceptance.objects.filter(pk=acceptance.pk).update(paid_plan_notice_sent_at=timezone.now())
    return log.status


@shared_task(autoretry_for=(Exception,), retry_backoff=30, max_retries=3)
def send_early_exit_invoice(charge_id: int):
    """Clause 5.4 early-exit charge notice."""
    charge = EarlyExitCharge.objects.select_related("acceptance").get(pk=charge_id)
    if charge.emailed_at:
        return "already-emailed"
    log = _notice(
        charge.acceptance,
        EmailLog.TYPE_AGREEMENT_NOTICE,
        "DiscountBuddy early-exit charge (clause 5.4)",
        "emails/agreement_early_exit",
        {
            "months_unpaid": charge.months_unpaid,
            "net_amount": f"{charge.net_amount:.2f}",
            "vat_amount": f"{charge.vat_amount:.2f}",
            "total_amount": f"{charge.total_amount:.2f}",
            "payment_instructions": _payment_instructions(),
        },
    )
    if log.status == EmailLog.STATUS_SENT:
        EarlyExitCharge.objects.filter(pk=charge.pk).update(emailed_at=timezone.now())
    return log.status


@shared_task
def send_agreement_update_notices(version_id: int, effective_date_iso: str):
    """Clause 14: email every restaurant on an older version about the new one."""
    from datetime import date

    version = AgreementVersion.objects.get(pk=version_id)
    effective = uk_date(date.fromisoformat(effective_date_iso))
    read_url = f"{settings.BACKEND_PUBLIC_URL}/merchant/api/agreements/read/{version.version}"
    sent = 0
    for acceptance in (
        AgreementAcceptance.objects.live()
        .filter(status=AgreementAcceptance.STATUS_APPROVED)
        .exclude(version=version)
        .select_related("version")
    ):
        log = _notice(
            acceptance,
            EmailLog.TYPE_AGREEMENT_NOTICE,
            f"We're updating our Partner Agreement on {effective}",
            "emails/agreement_update_notice",
            {"new_version": version.version, "effective_date": effective, "read_url": read_url},
        )
        sent += log.status == EmailLog.STATUS_SENT
    return sent
