"""Take a copy of the database (and the uploads), then thin the old ones out."""

from django.core.management.base import BaseCommand, CommandError

from apps.core import backups


class Command(BaseCommand):
    help = "Copy the database into BACKUP_DIR and keep a daily/weekly/monthly rota."

    def add_arguments(self, parser):
        parser.add_argument("--media", action="store_true", help="Also pack the uploaded files.")
        parser.add_argument("--daily", type=int, default=7)
        parser.add_argument("--weekly", type=int, default=4)
        parser.add_argument("--monthly", type=int, default=6)
        parser.add_argument("--no-rotate", action="store_true")

    def handle(self, *args, **options):
        try:
            made = backups.make(media=options["media"])
        except backups.BackupError as exc:
            raise CommandError(str(exc)) from exc
        for path in made:
            self.stdout.write(self.style.SUCCESS(f"Wrote {path} ({path.stat().st_size // 1024} KB)"))
        if not options["no_rotate"]:
            gone = backups.rotate(options["daily"], options["weekly"], options["monthly"])
            for path in gone:
                self.stdout.write(f"Removed {path.name}")
