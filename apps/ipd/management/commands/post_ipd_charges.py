"""Post last night's inpatient charges, and give back beds nobody came for.

Run once a day, just after midnight, from cron or Task Scheduler. Missing a night does
no harm: the next run posts every day that is absent, and running it twice posts
nothing the second time.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.ipd import billing, services
from apps.tenants.models import Tenant


class Command(BaseCommand):
    help = "Post daily bed, nursing and visit charges for every inpatient."

    def add_arguments(self, parser):
        parser.add_argument("--slug", help="Only this hospital.")

    def handle(self, *args, **options):
        tenants = Tenant.objects.all()
        if options["slug"]:
            tenants = tenants.filter(slug=options["slug"])
            if not tenants:
                raise CommandError(f"No hospital with slug '{options['slug']}'.")
        failed = []
        for tenant in tenants:
            try:
                stays, lines = billing.post_for_tenant(tenant)
                released = services.release_lapsed_reservations(tenant)
            except Exception as exc:
                # One hospital's bad row must not leave every other one unbilled.
                failed.append(tenant.slug)
                self.stderr.write(self.style.ERROR(f"{tenant.slug}: {exc}"))
                continue
            self.stdout.write(
                f"{tenant.slug}: {lines} charges for {stays} inpatients, {released} held beds released."
            )
        if failed:
            raise CommandError(f"Failed for: {', '.join(failed)}")
