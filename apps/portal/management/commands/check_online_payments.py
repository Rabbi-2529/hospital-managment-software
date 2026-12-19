from django.core.management.base import BaseCommand

from apps.core.jobs import each_hospital
from apps.portal.paying import settle_open, tidy


class Command(BaseCommand):
    help = "Ask the payment company about payments nobody came back from. Run it every ten minutes."

    def add_arguments(self, parser):
        parser.add_argument("--slug", help="Only this hospital.")

    def handle(self, *args, **options):
        each_hospital(tidy, options["slug"])
        for slug, count in each_hospital(settle_open, options["slug"]).items():
            if count is None:
                self.stderr.write(f"{slug}: it broke. See the log.")
            elif count:
                self.stdout.write(f"{slug}: {count} turned out to be paid.")
