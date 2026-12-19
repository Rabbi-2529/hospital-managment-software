"""Load the ICD-10 catalogue.

ICD-10 is global, not per hospital, so this is run once per installation by whoever
runs the platform -- not by a hospital. With no file given it loads the short starter
set bundled with the project, which is enough to use the diagnosis picker on day one;
a real deployment points it at the full WHO or national release.

The file is read as CSV with the columns code, title, chapter. Rows already present
are updated rather than duplicated, so re-running it to apply a newer release is safe.
"""

import csv
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.masters.models import Diagnosis

STARTER_FILE = Path(__file__).resolve().parents[2] / "data" / "icd10_starter.csv"


class Command(BaseCommand):
    help = "Import ICD-10 codes from a CSV file (code,title,chapter)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--file",
            help="CSV to read. Defaults to the starter set shipped with the project.",
        )
        parser.add_argument(
            "--replace",
            action="store_true",
            help="Deactivate codes that are not in the file instead of leaving them.",
        )

    def handle(self, *args, **options):
        path = Path(options["file"]) if options.get("file") else STARTER_FILE
        if not path.exists():
            raise CommandError(f"No such file: {path}")

        created = updated = 0
        seen = set()
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            missing = {"code", "title"} - {(name or "").lower() for name in (reader.fieldnames or [])}
            if missing:
                raise CommandError(f"The file needs these columns: {', '.join(sorted(missing))}.")

            with transaction.atomic():
                for row in reader:
                    code = (row.get("code") or "").strip().upper()
                    title = (row.get("title") or "").strip()
                    if not code or not title:
                        continue
                    seen.add(code)
                    # A three-character code is the category heading; the codes under
                    # it are the ones a clinician actually records against.
                    category = code.split(".")[0]
                    _, was_created = Diagnosis.objects.update_or_create(
                        code=code,
                        defaults={
                            "title": title,
                            "chapter": (row.get("chapter") or "").strip(),
                            "category": category,
                            "is_billable": "." in code or len(code) > 3,
                            "is_active": True,
                        },
                    )
                    created += was_created
                    updated += not was_created

                deactivated = 0
                if options["replace"]:
                    deactivated = Diagnosis.objects.exclude(code__in=seen).update(is_active=False)

        self.stdout.write(
            self.style.SUCCESS(
                f"ICD-10: {created} added, {updated} updated"
                + (f", {deactivated} deactivated" if options["replace"] else "")
                + f" (from {path.name})."
            )
        )
