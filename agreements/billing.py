"""Money rules from clauses 4 and 5. Amounts in GBP as Decimal."""
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.utils import timezone

COMMITMENT_MONTHS = 6


def months_paid_so_far(acceptance, today=None) -> int:
    """
    Fees are paid monthly in advance, so every Commitment month that has started
    counts as paid. Before the Paid Start Date (Free Period) nothing is paid.
    """
    today = today or timezone.localdate()
    start = acceptance.paid_start_date
    if not start or today < start:
        return 0
    months = (today.year - start.year) * 12 + (today.month - start.month)
    if today.day >= start.day:
        months += 1
    return max(0, min(COMMITMENT_MONTHS, months))


def early_exit_months_unpaid(acceptance, today=None) -> int:
    """
    Unpaid Commitment months for an early exit (clause 5.4). Zero when there is nothing
    to charge: still in the Free Period (no Paid Start Date yet, or it hasn't arrived)
    or the 6-month Commitment has already ended.
    """
    today = today or timezone.localdate()
    start = acceptance.paid_start_date
    if not start or today < start:
        return 0
    if acceptance.commitment_end_date and today > acceptance.commitment_end_date:
        return 0
    return COMMITMENT_MONTHS - months_paid_so_far(acceptance, today)


def early_exit_amounts(months_unpaid: int):
    """(net, vat, total). Net is capped at £200 before VAT."""
    months_unpaid = max(0, min(COMMITMENT_MONTHS, int(months_unpaid)))
    fee = Decimal(settings.PAID_PLAN_MONTHLY_FEE_GBP)
    cap = Decimal(settings.EARLY_EXIT_CAP_GBP)
    net = min(fee * months_unpaid, cap)
    vat = Decimal("0.00")
    if settings.VAT_REGISTERED:
        vat = (net * Decimal(settings.VAT_RATE_PERCENT) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    net = net.quantize(Decimal("0.01"))
    return net, vat, (net + vat).quantize(Decimal("0.01"))
