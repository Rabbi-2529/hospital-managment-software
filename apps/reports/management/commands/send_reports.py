from django.core.management.base import BaseCommand

from apps.core.jobs import each_hospital
from apps.reports.sending import send_due


class Command(BaseCommand):
    help = "Email the scheduled reports that are due. Run it every hour, or once early each morning."

    def add_arguments(self, parser):
        parser.add_argument("--slug", help="Only this hospital.")

    def handle(self, *args, **options):
        for slug, answer in each_hospital(send_due, options["slug"]).items():
            if answer is None:
                self.stderr.write(f"{slug}: it broke. See the log.")
            elif any(answer):
                self.stdout.write(f"{slug}: {answer[0]} sent, {answer[1]} with a problem.")
