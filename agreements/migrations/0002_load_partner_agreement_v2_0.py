"""Load legal/partner_agreement/v2.0.html as the current AgreementVersion."""
import hashlib
from datetime import datetime, timezone as dt_timezone
from pathlib import Path

from django.conf import settings
from django.db import migrations

VERSION = "2.0"


def load(apps, schema_editor):
    AgreementVersion = apps.get_model("agreements", "AgreementVersion")
    if AgreementVersion.objects.filter(version=VERSION).exists():
        return
    body = (Path(settings.BASE_DIR) / "legal" / "partner_agreement" / f"v{VERSION}.html").read_text(encoding="utf-8")
    AgreementVersion.objects.filter(is_current=True).update(is_current=False)
    AgreementVersion.objects.create(
        version=VERSION,
        title="Restaurant Partner Agreement",
        body_html=body,
        # Historical models don't run AgreementVersion.save(), so hash here.
        sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(),
        published_at=datetime(2026, 12, 15, tzinfo=dt_timezone.utc),
        is_current=True,
    )


def unload(apps, schema_editor):
    AgreementVersion = apps.get_model("agreements", "AgreementVersion")
    AgreementVersion.objects.filter(version=VERSION, acceptances__isnull=True).delete()


class Migration(migrations.Migration):
    dependencies = [("agreements", "0001_initial")]
    operations = [migrations.RunPython(load, unload)]
