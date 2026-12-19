"""Switch off the sign-in of everybody whose last day has passed.

Run it once a day, just after midnight, from cron or Task Scheduler. Recording somebody's
last day on or after it does the same at once, so this is for the ones who gave notice.
"""

from django.core.management.base import BaseCommand

from apps.hrm import people
from apps.tenants.models import Tenant


class Command(BaseCommand):
    help = "Close the accounts of staff who have left."

    def handle(self, *args, **options):
        for tenant in Tenant.objects.all():
            self.stdout.write(f"{tenant.slug}: {people.close_accounts(tenant)} accounts closed.")
