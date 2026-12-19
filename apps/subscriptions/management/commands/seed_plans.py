"""Create the standard price list.

Idempotent: run it on a fresh installation, or again after adding a module, and it
updates the plans it owns without touching anything a hospital is already on.
"""

from decimal import Decimal

from django.core.management.base import BaseCommand

from apps.subscriptions.models import BillingPeriod, Plan

PLANS = [
    {
        # A medicine shop that is not a hospital: the pharmacy and nothing else, so no
        # patients, wards or doctors in its menu. What MediPOS sold on its own.
        "slug": "pharmacy",
        "name": "Pharmacy",
        "tagline": "A medicine shop: the counter, the stock and the suppliers",
        "price": Decimal("1500.00"),
        "period": BillingPeriod.MONTHLY,
        "trial_days": 14,
        "modules": ["pharmacy"],
        "max_branches": 1,
        "max_users": 5,
        "max_beds": 0,
        "max_patients": 0,
        "storage_mb": 2048,
        "sort_order": 0,
    },
    # A part of the system on its own, for a business that wants only that. As with the
    # Pharmacy plan, the prices are placeholders until pricing is decided.
    {
        "slug": "inventory",
        "name": "Inventory",
        "tagline": "A store and its assets: stock, requisitions, the asset register",
        "price": Decimal("2000.00"),
        "period": BillingPeriod.MONTHLY,
        "trial_days": 14,
        "modules": ["inventory"],
        "max_branches": 1,
        "max_users": 10,
        "max_beds": 0,
        "max_patients": 0,
        "storage_mb": 2048,
        "sort_order": 0,
    },
    {
        "slug": "hr-payroll",
        "name": "HR and payroll",
        "tagline": "Staff, check-in and check-out, leave, salaries and payslips",
        "price": Decimal("2500.00"),
        "period": BillingPeriod.MONTHLY,
        "trial_days": 14,
        "modules": ["hr"],
        "max_branches": 1,
        "max_users": 50,
        "max_beds": 0,
        "max_patients": 0,
        "storage_mb": 2048,
        "sort_order": 0,
    },
    {
        "slug": "accounts",
        "name": "Accounts",
        "tagline": "The books: journal, ledgers, profit and loss, balance sheet",
        "price": Decimal("2000.00"),
        "period": BillingPeriod.MONTHLY,
        "trial_days": 14,
        "modules": ["accounting"],
        "max_branches": 1,
        "max_users": 5,
        "max_beds": 0,
        "max_patients": 0,
        "storage_mb": 2048,
        "sort_order": 0,
    },
    {
        "slug": "starter",
        "name": "Starter",
        "tagline": "A single clinic finding its feet",
        "price": Decimal("4500.00"),
        "period": BillingPeriod.MONTHLY,
        "trial_days": 14,
        "modules": ["opd", "billing"],
        "max_branches": 1,
        "max_users": 10,
        "max_beds": 0,
        "max_patients": 5000,
        "storage_mb": 2048,
        "sort_order": 1,
    },
    {
        "slug": "clinic",
        "name": "Clinic",
        "tagline": "Outpatients, pharmacy and a small lab",
        "price": Decimal("9500.00"),
        "period": BillingPeriod.MONTHLY,
        "trial_days": 14,
        "modules": ["opd", "billing", "pharmacy", "lab", "inventory"],
        "max_branches": 2,
        "max_users": 30,
        "max_beds": 25,
        "max_patients": 25000,
        "storage_mb": 10240,
        "is_featured": True,
        "sort_order": 2,
    },
    {
        "slug": "hospital",
        "name": "Hospital",
        "tagline": "Wards, theatre and everything clinical",
        "price": Decimal("22000.00"),
        "period": BillingPeriod.MONTHLY,
        "trial_days": 21,
        "modules": [
            "opd",
            "ipd",
            "emergency",
            "lab",
            "radiology",
            "pharmacy",
            "inventory",
            "billing",
            "hr",
            "accounting",
            "portal",
        ],
        "max_branches": 5,
        "max_users": 150,
        "max_beds": 250,
        "max_patients": 0,
        "storage_mb": 51200,
        "sort_order": 3,
    },
    {
        "slug": "group",
        "name": "Group",
        "tagline": "Several hospitals under one roof, with the API",
        "price": Decimal("480000.00"),
        "period": BillingPeriod.YEARLY,
        "trial_days": 30,
        "modules": [
            "opd",
            "ipd",
            "emergency",
            "lab",
            "radiology",
            "pharmacy",
            "inventory",
            "billing",
            "bloodbank",
            "ambulance",
            "hr",
            "accounting",
            "portal",
            "api",
        ],
        "max_branches": 0,
        "max_users": 0,
        "max_beds": 0,
        "max_patients": 0,
        "storage_mb": 0,
        "sort_order": 4,
    },
]


class Command(BaseCommand):
    help = "Create or refresh the standard subscription plans."

    def handle(self, *args, **options):
        for spec in PLANS:
            plan, created = Plan.objects.update_or_create(slug=spec["slug"], defaults=spec)
            word = "created" if created else "updated"
            self.stdout.write(f"  {plan.name:10} {plan.price} {plan.currency}/{plan.period}  ({word})")
        self.stdout.write(self.style.SUCCESS(f"{len(PLANS)} plans ready."))
