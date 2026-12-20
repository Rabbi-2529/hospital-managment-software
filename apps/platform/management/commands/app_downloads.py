"""The apps hospitals can download from **Get the app**, put in place from the server.

    manage.py app_downloads list
    manage.py app_downloads put staff_windows /tmp/Hospital-Setup-1.0.0.exe --app-version 1.0.0
    manage.py app_downloads link staff_mac https://example.com/Hospital-1.0.0.dmg --app-version 1.0.0
    manage.py app_downloads remove staff_linux

The console's **Apps to download** page does the same for files under its upload limit;
this is for the desktop installers, which are bigger.
"""

from pathlib import Path

from django.core.files import File
from django.core.management.base import BaseCommand, CommandError

from apps.platform.models import APP_FILES, AppDownload, AppKind


class Command(BaseCommand):
    help = "List, put in place, link or remove the apps hospitals can download."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["list", "put", "link", "remove"])
        parser.add_argument("kind", nargs="?", choices=AppKind.values)
        parser.add_argument("source", nargs="?", help="The file (put) or the address (link).")
        parser.add_argument("--app-version", dest="app_version", default=None)
        parser.add_argument("--note", default=None)

    def handle(self, *args, action, kind, source, app_version, note, **options):
        if action == "list":
            rows = {row.kind: row for row in AppDownload.objects.all()}
            for value, label in AppKind.choices:
                row = rows.get(value)
                where = (row.file.name if row and row.file else row.link if row else "") or "-"
                self.stdout.write(f"{value:16} {label:28} {(row.version if row else ''):10} {where}")
            return
        if not kind:
            raise CommandError("Say which app: " + ", ".join(AppKind.values))
        row = AppDownload.objects.filter(kind=kind).first() or AppDownload(kind=kind)
        old = row.file.name if row.file else ""
        if action == "remove":
            row.file, row.link = None, ""
        elif action == "link":
            if not source or not source.startswith("https://"):
                raise CommandError("Give an https:// address.")
            row.file, row.link = None, source
        else:
            path = Path(source or "")
            if not path.is_file():
                raise CommandError(f"No file at {source!r}.")
            allowed = APP_FILES[kind]
            ending = next((end for end in allowed if path.name.lower().endswith(end)), None)
            if ending is None:
                raise CommandError(f"This app has to be one of: {', '.join(allowed)}.")
            start = allowed[ending]
            with path.open("rb") as handle:
                if start is not None and handle.read(len(start)) != start:
                    raise CommandError("The file is not the kind its name says.")
                handle.seek(0)
                row.file.save(path.name, File(handle), save=False)
            row.link = ""
        if app_version is not None:
            row.version = app_version
        if note is not None:
            row.note = note
        row.save()
        if old and old != (row.file.name if row.file else ""):
            row.file.storage.delete(old)
        self.stdout.write(self.style.SUCCESS(f"{row.get_kind_display()}: {action} done."))
