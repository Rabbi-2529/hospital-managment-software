"""Make the vendor's signing key, once: `manage.py licence_keypair`.

The private half signs every licence and must never leave the vendor: it is written
outside the project (default ~/.hms-licence/signing-key.pem), never into it, and never
over an existing key. Lose it and no new licence can be issued for copies already out
there; leak it and anyone can issue them. Keep a copy somewhere safe and offline.

The public half is added to apps/licensing/vendor.pub, which ships with every copy.
"""

from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.licensing import keys

DEFAULT = Path.home() / ".hms-licence" / "signing-key.pem"


class Command(BaseCommand):
    help = "Make the signing key licences are issued with, and add its public half to vendor.pub."

    def add_arguments(self, parser):
        parser.add_argument(
            "--out", default=str(DEFAULT), help=f"Where the private key goes (default {DEFAULT})."
        )

    def handle(self, *args, out, **options):
        path = Path(out).expanduser().resolve()
        if path.is_relative_to(Path(settings.BASE_DIR).resolve()):
            raise CommandError(
                "The signing key must not live inside the project, where it could be committed."
            )
        if path.exists():
            raise CommandError(f"{path} already exists. Move it away first if you really mean to replace it.")
        private = keys.new_private()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(keys.private_pem(private))
        try:
            path.chmod(0o600)
        except OSError:
            pass
        line = keys.public_line(private)
        existing = keys.VENDOR_KEYS.read_text(encoding="utf-8") if keys.VENDOR_KEYS.exists() else ""
        with keys.VENDOR_KEYS.open("a", encoding="utf-8", newline="\n") as handle:
            if not existing:
                handle.write("# Public keys that licences are checked against; one per line.\n")
            handle.write(f"{line}  # made {date.today().isoformat()}\n")
        self.stdout.write(self.style.SUCCESS(f"Signing key written to {path}"))
        self.stdout.write(f"Public key added to {keys.VENDOR_KEYS}")
        self.stdout.write(
            "Back the signing key up somewhere safe and offline; it is the only way to issue licences."
        )
