from django.core.management.base import BaseCommand

from apps.core.jobs import each_hospital
from apps.notifications.daily import run


class Command(BaseCommand):
    help = "Birthdays, unpaid bills and low stock. Run it once each morning."

    def add_arguments(self, parser):
        parser.add_argument("--slug", help="Only this hospital.")

    def handle(self, *args, **options):
        for slug, written in each_hospital(run, options["slug"]).items():
            if written is None:
                self.stderr.write(f"{slug}: it broke. See the log.")
            elif written:
                self.stdout.write(f"{slug}: {written} patients written to.")
