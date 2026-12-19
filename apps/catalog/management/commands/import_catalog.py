"""Load a medicine list into the shared catalogue.

    python manage.py import_catalog --dgda           DGDA's register, as it ships in apps/catalog/data
    python manage.py import_catalog path/to/list.csv DGDA's "Export All to Excel (CSV)", or any list
                                                     with a brand name column (.csv or .csv.gz)

Rows already in the catalogue (same brand, strength, form and maker) are refreshed, so a newer
DGDA export can be loaded over an older one. DGDA's list: dgda.gov.bd, then Allopathic drug
database, then Medicine Information, then Export All to Excel (CSV).
"""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.catalog.services import import_catalog, read_rows

DATA = Path(__file__).resolve().parents[2] / "data"


def bundled_dgda():
    found = sorted(DATA.glob("dgda-medicines-*.csv.gz"))
    if not found:
        raise CommandError(f"No DGDA list in {DATA}.")
    return found[-1]


class Command(BaseCommand):
    help = "Load DGDA's medicine register (--dgda), or a CSV medicine list, into the shared catalogue."

    def add_arguments(self, parser):
        parser.add_argument("file", nargs="?", help="A .csv or .csv.gz file.")
        parser.add_argument(
            "--dgda", action="store_true", help="Use the DGDA register that ships with the system."
        )

    def handle(self, *args, **options):
        if options["dgda"] == bool(options["file"]):
            raise CommandError("Give a file, or --dgda.")
        path = bundled_dgda() if options["dgda"] else Path(options["file"])
        if not path.is_file():
            raise CommandError(f"No such file: {path}")
        result = import_catalog(read_rows(path.read_bytes(), path.name))
        self.stdout.write(
            self.style.SUCCESS(
                f"{path.name}: {result.created} added, {result.updated} refreshed; left out "
                f"{result.duplicates} repeated rows and {result.not_for_pharmacies} raw materials."
            )
        )
        if result.errors:
            self.stdout.write(f"{len(result.errors)} rows with problems, for example:")
            for number, problem in result.errors[:10]:
                self.stdout.write(f"  row {number}: {problem}")
