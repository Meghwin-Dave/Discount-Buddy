"""Filling the versioned agreement template and turning it into a PDF."""
import base64
import html
import re
from functools import lru_cache
from pathlib import Path

from django.utils import timezone

PLACEHOLDER_RE = re.compile(r"{{\s*([a-zA-Z0-9_]+)\s*}}")
NOT_PROVIDED = "Not provided"
ASSETS = Path(__file__).resolve().parent / "assets"

# Labels used when showing the blank agreement in the app before acceptance.
BLANK_LABELS = {
    "restaurant_name": "Your restaurant name",
    "restaurant_address": "Your restaurant address",
    "restaurant_mobile": "Your mobile number",
    "restaurant_email": "Your email address",
    "agreement_date": "Date you accept",
    "accepted_by_name": "Your name",
    "accepted_at": "Date and time you accept",
    "otp_channel": "email",
    "approved_at": "Date we approve your restaurant",
    "acceptance_id": "Given when you accept",
    "document_sha256": "Given when you accept",
}


@lru_cache(maxsize=None)
def _data_uri(name: str, mime: str) -> str:
    return f"data:{mime};base64," + base64.b64encode((ASSETS / name).read_bytes()).decode("ascii")


def asset_values() -> dict:
    return {
        "logo_src": _data_uri("discountbuddy-logo.png", "image/png"),
        "watermark_src": _data_uri("markitup-watermark.jpg", "image/jpeg"),
    }


def uk_date(value) -> str:
    if not value:
        return ""
    if hasattr(value, "hour"):
        value = timezone.localtime(value).date()
    return f"{value.day} {value:%B %Y}"


def uk_datetime(value) -> str:
    if not value:
        return ""
    local = timezone.localtime(value)
    return f"{local.day} {local:%B %Y, %H:%M} (UK time)"


def acceptance_values(acceptance) -> dict:
    """Every placeholder in section 1 of the brief, from the stored snapshot."""
    return {
        "restaurant_name": acceptance.restaurant_name,
        "restaurant_address": acceptance.restaurant_address,
        "restaurant_mobile": acceptance.restaurant_mobile,
        "restaurant_email": acceptance.restaurant_email,
        "agreement_date": uk_date(acceptance.accepted_at),
        "accepted_by_name": acceptance.accepted_by_name,
        "accepted_at": uk_datetime(acceptance.accepted_at),
        "otp_channel": acceptance.otp_channel,
        "approved_at": uk_date(acceptance.approved_at),
        "acceptance_id": str(acceptance.id),
        "document_sha256": acceptance.document_sha256,
    }


def fill_template(body_html: str, values: dict, *, blank_style: bool = False) -> str:
    """Replace every {{placeholder}}; missing values become "Not provided". Never leaves a raw placeholder."""
    merged = {**asset_values(), **values}

    def sub(match):
        key = match.group(1)
        value = merged.get(key)
        if key in ("logo_src", "watermark_src"):
            return value or ""
        if value in (None, ""):
            if blank_style and key in BLANK_LABELS:
                return f'<span class="placeholder-blank">[{html.escape(BLANK_LABELS[key])}]</span>'
            return NOT_PROVIDED
        return html.escape(str(value))

    filled = PLACEHOLDER_RE.sub(sub, body_html)
    if PLACEHOLDER_RE.search(filled):  # pragma: no cover - defensive
        raise ValueError("Agreement still contains a raw placeholder")
    return filled


def blank_agreement_html(version) -> str:
    """The agreement as shown in the app before acceptance (same text the hash covers)."""
    return fill_template(version.body_html, {}, blank_style=True)


def key_terms(version):
    """[(label, text)] from the "Key terms at a glance" table, so the app never duplicates wording."""
    match = re.search(r'<table class="terms">(.*?)</table>', version.body_html, re.S)
    if not match:
        return []
    rows = re.findall(r"<tr><th>(.*?)</th><td>(.*?)</td></tr>", match.group(1), re.S)
    clean = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s)).strip()
    return [{"label": clean(label), "text": clean(text)} for label, text in rows]


def render_pdf(filled_html: str) -> bytes:
    """HTML -> PDF with WeasyPrint (needs Pango on the server; see requirements.txt)."""
    from weasyprint import HTML

    return HTML(string=filled_html).write_pdf()
