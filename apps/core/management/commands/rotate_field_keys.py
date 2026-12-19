"""Encrypt every encrypted value again with the first key, and work the fingerprints out again.

After putting a new key at the front of FIELD_ENCRYPTION_KEYS (keeping the old ones after it),
or after changing FIELD_DIGEST_KEY. When it has finished, the old keys can be taken out.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.core import crypto


class Command(BaseCommand):
    help = "Re-encrypt every encrypted field with the newest key and recompute fingerprints."

    def handle(self, *args, **options):
        total = 0
        for model, fields in crypto.encrypted_models():
            with transaction.atomic():
                n = crypto.rewrite(model, fields, how=crypto.reencrypt)
            total += n
            names = ", ".join(f.name for f in fields)
            self.stdout.write(f"{model._meta.label}: {n} rows ({names})")
        self.stdout.write(self.style.SUCCESS(f"Done: {total} rows written with the newest key."))
