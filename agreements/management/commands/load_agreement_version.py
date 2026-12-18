"""
Publish a new agreement version from legal/partner_agreement/v<version>.html.

    python manage.py load_agreement_version 2.1 --title "Restaurant Partner Agreement"

It is NOT made current here: in Django admin use “Make current and email
restaurants on older versions” so the 30-day notice goes out (clause 14).
"""
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from agreements.models import AgreementVersion


class Command(BaseCommand):
    help = "Load legal/partner_agreement/v<version>.html as an AgreementVersion"

    def add_arguments(self, parser):
        parser.add_argument("version")
        parser.add_argument("--title", default="Restaurant Partner Agreement")

    def handle(self, version, title, **options):
        path = Path(settings.BASE_DIR) / "legal" / "partner_agreement" / f"v{version}.html"
        if not path.exists():
            raise CommandError(f"{path} not found")
        if AgreementVersion.objects.filter(version=version).exists():
            raise CommandError(f"Version {version} already exists (versions are never overwritten).")
        obj = AgreementVersion.objects.create(
            version=version, title=title, body_html=path.read_text(encoding="utf-8"),
            published_at=timezone.now(), is_current=False,
        )
        self.stdout.write(self.style.SUCCESS(f"Loaded v{obj.version} (sha256 {obj.sha256})"))
