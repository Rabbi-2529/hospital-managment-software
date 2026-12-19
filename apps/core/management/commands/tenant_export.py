"""Hand a hospital everything it has here, in one zip (the GDPR-style export)."""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.core import tenant_data
from apps.tenants.models import Tenant


class Command(BaseCommand):
    help = "Write one hospital's rows (as JSON) and uploaded files into a zip."

    def add_arguments(self, parser):
        parser.add_argument("--tenant", required=True, help="The hospital's slug.")
        parser.add_argument("--output", help="Where to write the zip. Default: exports/<slug>-<date>.zip")

    def handle(self, *args, **options):
        tenant = Tenant.objects.filter(slug=options["tenant"]).first()
        if tenant is None:
            raise CommandError(f"No hospital with slug '{options['tenant']}'.")
        stamp = timezone.localtime().strftime("%Y%m%d-%H%M%S")
        target = options["output"] or settings.BASE_DIR / "exports" / f"{tenant.slug}-{stamp}.zip"
        manifest = tenant_data.export(tenant, target)
        rows = sum(manifest["rows"].values())
        self.stdout.write(
            self.style.SUCCESS(
                f"{tenant.name}: {rows} rows and {manifest['files']} files written to {target}"
            )
        )
