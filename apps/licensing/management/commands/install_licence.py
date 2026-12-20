"""Install a licence key from the command line: `manage.py install_licence <key>`.

The same as the console's Licence page; handy on a new server before anyone can sign in.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.licensing.keys import BadKey, read
from apps.licensing.models import InstalledLicence
from apps.licensing.state import forget


class Command(BaseCommand):
    help = "Install a licence key for this copy."

    def add_arguments(self, parser):
        parser.add_argument("key", help="The key, as issued.")

    def handle(self, *args, key, **options):
        text = "".join(key.split())
        try:
            licence = read(text)
        except BadKey as exc:
            raise CommandError(str(exc)) from exc
        InstalledLicence.objects.create(key=text, licensee=licence.licensee, expires=licence.expires)
        forget()
        self.stdout.write(
            self.style.SUCCESS(f"Licensed to {licence.licensee} until {licence.expires:%d %b %Y}.")
        )
