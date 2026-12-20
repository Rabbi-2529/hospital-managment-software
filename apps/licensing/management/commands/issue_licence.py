"""Issue a licence key: `manage.py issue_licence --to "City Hospital" --months 12`.

Run by the vendor, with the signing key from `licence_keypair`. Prints the key, which the
hospital pastes into the console's Licence page (or sets as LICENCE_KEY).
"""

import calendar
import os
import uuid
from datetime import date
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.licensing import keys
from apps.subscriptions.features import MODULE_KEYS

from .licence_keypair import DEFAULT


def add_months(day, months):
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


class Command(BaseCommand):
    help = "Issue a signed licence key for one installation."

    def add_arguments(self, parser):
        parser.add_argument("--to", required=True, help="Who the copy is licensed to, as it should be shown.")
        when = parser.add_mutually_exclusive_group()
        when.add_argument("--expires", help="Last day of the licence, YYYY-MM-DD.")
        when.add_argument(
            "--months", type=int, default=12, help="Or: this many months from today (default 12)."
        )
        parser.add_argument(
            "--modules",
            default="all",
            help=f"Comma-separated modules, or 'all' (default). Known: {', '.join(MODULE_KEYS)}.",
        )
        parser.add_argument(
            "--hospitals", type=int, default=1, help="Hospitals allowed (default 1; 0 = no limit)."
        )
        parser.add_argument("--branches", type=int, default=0, help="Branches allowed in all (0 = no limit).")
        parser.add_argument("--users", type=int, default=0, help="Staff accounts in use (0 = no limit).")
        parser.add_argument(
            "--note", default="", help="Anything to remember about this key (shown in the console)."
        )
        parser.add_argument(
            "--signing-key",
            default=os.environ.get("HMS_LICENCE_SIGNING_KEY", str(DEFAULT)),
            help="The private key from licence_keypair (or HMS_LICENCE_SIGNING_KEY).",
        )

    def handle(self, *args, **options):
        path = Path(options["signing_key"]).expanduser()
        if not path.exists():
            raise CommandError(f"No signing key at {path}. Make one with `manage.py licence_keypair`.")
        private = keys.load_private(path)

        today = date.today()
        if options["expires"]:
            try:
                expires = date.fromisoformat(options["expires"])
            except ValueError as exc:
                raise CommandError("--expires must look like 2027-12-31.") from exc
        else:
            expires = add_months(today, options["months"])
        if expires < today:
            raise CommandError("That licence would already have expired.")

        modules = None
        if options["modules"].strip().lower() != "all":
            modules = [m.strip() for m in options["modules"].split(",") if m.strip()]
            unknown = sorted(set(modules) - set(MODULE_KEYS))
            if unknown:
                raise CommandError(f"Unknown modules: {', '.join(unknown)}. Known: {', '.join(MODULE_KEYS)}.")
        for name in keys.LIMITS:
            if options[name] < 0:
                raise CommandError(f"--{name} cannot be negative.")

        key = keys.sign(
            private,
            id=uuid.uuid4().hex[:12],
            licensee=options["to"].strip(),
            issued=today,
            expires=expires,
            modules=modules,
            limits={name: options[name] for name in keys.LIMITS},
            note=options["note"].strip(),
        )
        mine = keys.public_line(private)
        if mine not in (keys.VENDOR_KEYS.read_text(encoding="utf-8") if keys.VENDOR_KEYS.exists() else ""):
            self.stderr.write(
                self.style.WARNING(
                    "This signing key's public half is not in apps/licensing/vendor.pub: copies built from "
                    "this project will refuse the key."
                )
            )
        self.stdout.write(key)
