from django.core.management import call_command
from django.core.management.base import BaseCommand

from apps.core.jobs import each_hospital
from apps.notifications.outbox import send_waiting


class Command(BaseCommand):
    help = "Send the messages that are waiting, appointment reminders included. Run it every minute."

    def add_arguments(self, parser):
        parser.add_argument("--slug", help="Only this hospital.")

    def handle(self, *args, **options):
        call_command(
            "send_appointment_reminders",
            *(["--slug", options["slug"]] if options["slug"] else []),
            stdout=self.stdout,
        )
        for slug, answer in each_hospital(send_waiting, options["slug"]).items():
            if answer is None:
                self.stderr.write(f"{slug}: it broke. See the log.")
            elif any(answer):
                self.stdout.write(f"{slug}: {answer[0]} sent, {answer[1]} not sent.")
