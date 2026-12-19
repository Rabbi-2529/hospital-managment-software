"""Remove a hospital and everything it owns, for good."""

from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError

from apps.core import tenant_data
from apps.tenants.models import Tenant


class Command(BaseCommand):
    help = "Delete one hospital, every row it owns and its uploaded files. Cannot be undone."

    def add_arguments(self, parser):
        parser.add_argument("--tenant", required=True, help="The hospital's slug.")
        parser.add_argument("--confirm", help="Type the slug again. Without it, only shows what would go.")
        parser.add_argument("--export-to", help="Write the hospital's export here first.")

    def handle(self, *args, **options):
        tenant = Tenant.objects.filter(slug=options["tenant"]).first()
        if tenant is None:
            raise CommandError(f"No hospital with slug '{options['tenant']}'.")
        found = tenant_data.counts(tenant)
        self.stdout.write(f"{tenant.name} ({tenant.slug}) owns {sum(found.values())} rows:")
        for label, n in sorted(found.items()):
            self.stdout.write(f"  {label}: {n}")
        if options["confirm"] != tenant.slug:
            self.stdout.write(
                self.style.WARNING("Nothing deleted. Pass --confirm <slug> to delete it for good.")
            )
            return
        if options["export_to"]:
            tenant_data.export(tenant, options["export_to"])
            self.stdout.write(f"Export written to {options['export_to']}")
        try:
            removed = tenant_data.purge(tenant)
        except IntegrityError as exc:
            raise CommandError(
                f"Stopped, nothing deleted: another hospital's row points here ({exc})."
            ) from exc
        self.stdout.write(
            self.style.SUCCESS(f"Deleted {tenant.slug}: {sum(removed.values())} rows and its files.")
        )
