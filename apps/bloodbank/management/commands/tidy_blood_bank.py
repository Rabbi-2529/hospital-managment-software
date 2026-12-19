"""Put back blood held for a patient whose sample is now too old to trust.

Run it every few hours from cron or Task Scheduler. The bench does the same thing for
itself whenever it groups a new sample, so a missed run only leaves a bag on hold for
longer than it needed to be.
"""

from django.core.management.base import BaseCommand

from apps.bloodbank import bank
from apps.tenants.models import Tenant


class Command(BaseCommand):
    help = "Release cross-matched units that have been held for too long."

    def handle(self, *args, **options):
        for tenant in Tenant.objects.all():
            self.stdout.write(f"{tenant.slug}: {bank.release_stale(tenant)} units put back.")
