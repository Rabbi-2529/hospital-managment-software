from django.core.management.base import BaseCommand

from apps.api import hooks, keys
from apps.core.jobs import each_hospital


class Command(BaseCommand):
    help = "Tell other systems what has happened. Run it every minute."

    def add_arguments(self, parser):
        parser.add_argument("--slug", help="Only this hospital.")

    def handle(self, *args, **options):
        each_hospital(keys.tidy, options["slug"])
        for slug, answer in each_hospital(hooks.send_waiting, options["slug"]).items():
            if answer is None:
                self.stderr.write(f"{slug}: it broke. See the log.")
            elif any(answer):
                self.stdout.write(f"{slug}: {answer[0]} delivered, {answer[1]} not delivered.")
