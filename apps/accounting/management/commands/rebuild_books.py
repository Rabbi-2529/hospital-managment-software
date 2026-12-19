"""Make a business's books afresh from its documents.

For a business that switches the books on after it has been working, after bringing a MediPOS
shop across, or after a posting failed and was logged. Entries written by hand are kept.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.accounting import posting
from apps.tenants.models import Tenant


class Command(BaseCommand):
    help = "Make the books afresh from bills, payments, sales, deliveries and salaries."

    def add_arguments(self, parser):
        parser.add_argument(
            "--tenant", help="This business's slug. Every business that keeps books, if left out."
        )

    def handle(self, *args, **options):
        tenants = Tenant.objects.all()
        if options["tenant"]:
            tenants = tenants.filter(slug=options["tenant"])
            if not tenants.exists():
                raise CommandError(f"No business called {options['tenant']}.")
        for tenant in tenants:
            if not posting.is_on(tenant):
                self.stdout.write(f"{tenant.slug}: its plan has no books.")
                continue
            count = posting.rebuild(tenant)
            self.stdout.write(f"{tenant.slug}: {count} entries.")
