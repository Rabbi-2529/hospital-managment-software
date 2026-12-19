"""Bring one MediPOS pharmacy's medicines, stock, suppliers, customers and dues across.

    manage.py import_medipos shop.json --tenant green-life [--shop 2] [--outlet 3]
        [--store 7] [--dry-run]

See apps/pharmacy/medipos.py for what it reads and how it matches what is already here.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.core.tenancy import tenant_context
from apps.pharmacy import medipos
from apps.pharmacy.models import Store
from apps.tenants.models import Tenant


class Command(BaseCommand):
    help = "Bring one MediPOS pharmacy across from a MediPOS dumpdata file."

    def add_arguments(self, parser):
        parser.add_argument("file", help="What MediPOS's dumpdata wrote.")
        parser.add_argument("--tenant", required=True, help="This business's slug.")
        parser.add_argument("--shop", help="The MediPOS pharmacy, by id or slug, when the file has several.")
        parser.add_argument("--outlet", help="The MediPOS outlet whose stock comes across, by id or code.")
        parser.add_argument("--store", type=int, help="The store here it goes into. The first that sells.")
        parser.add_argument("--dry-run", action="store_true", help="Show what it would do, and keep nothing.")

    def handle(self, *args, **options):
        tenant = Tenant.objects.filter(slug=options["tenant"]).first()
        if tenant is None:
            raise CommandError(f"No business called {options['tenant']}.")
        store = None
        if options["store"]:
            with tenant_context(tenant):
                store = Store.objects.filter(pk=options["store"]).first()
            if store is None:
                raise CommandError(f"{tenant} has no store {options['store']}.")
        try:
            data = medipos.read(options["file"])
            summary = medipos.bring_across(
                data,
                tenant,
                store=store,
                shop=options["shop"],
                outlet=options["outlet"],
                dry_run=options["dry_run"],
            )
        except medipos.MediposError as exc:
            raise CommandError(str(exc)) from exc
        for line in summary.lines():
            self.stdout.write(line)
