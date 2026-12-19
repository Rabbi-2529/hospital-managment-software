"""Prove the newest backup can be restored, without touching the live database."""

from django.core.management.base import BaseCommand, CommandError

from apps.core import backups


class Command(BaseCommand):
    help = "Restore a backup somewhere harmless and compare it with the live database."

    def add_arguments(self, parser):
        parser.add_argument("--file", help="A copy in BACKUP_DIR. Default: the newest.")
        parser.add_argument("--into", help="PostgreSQL: an empty database kept for drills.")

    def handle(self, *args, **options):
        try:
            found = backups.drill(options["file"], options["into"])
        except backups.BackupError as exc:
            raise CommandError(str(exc)) from exc
        if found["tables"] is None:
            self.stdout.write(self.style.SUCCESS(f"{found['copy']} restores."))
            return
        self.stdout.write(f"{found['copy']}: {found['tables']} tables, {found['rows']} rows restored.")
        for table, (then, now) in sorted(found["differences"].items()):
            self.stdout.write(f"  {table}: {then} in the copy, {now} now")
        if found["differences"]:
            self.stdout.write(self.style.WARNING("Rows were added or removed since the copy was taken."))
        else:
            self.stdout.write(self.style.SUCCESS("The copy matches the live database."))
