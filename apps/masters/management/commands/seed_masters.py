"""Fill a hospital's master lists with a workable starting set.

Two jobs in one command. Without `--demo` it creates only what every hospital needs
whatever it does -- units, payment modes, discount reasons, service categories, VAT,
the numbering series and a main branch. With `--demo` it adds a plausible hospital on
top: departments, a block with floors, wards, rooms, beds and a priced service list,
so the clinical phases have something real to be developed and demonstrated against.
"""

from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError

from apps.bloodbank.bank import ensure_default_components
from apps.core.tenancy import tenant_context
from apps.hrm.people import ensure_default_leave_and_pay
from apps.inventory.assets import ensure_default_asset_categories
from apps.inventory.stock import ensure_default_storeroom
from apps.masters.models import (
    Bed,
    BedType,
    Block,
    Department,
    DepartmentKind,
    Designation,
    Floor,
    Room,
    Service,
    ServiceCategory,
    Shift,
    Ward,
    WardGender,
)
from apps.masters.services import ensure_default_masters, ensure_main_branch
from apps.pharmacy.stock import ensure_default_store
from apps.radiology.services import ensure_default_imaging
from apps.tenants.models import Tenant
from apps.theatre.services import ensure_default_theatre

DEMO_DEPARTMENTS = [
    ("Outpatients", "OPD", DepartmentKind.CLINICAL),
    ("Emergency", "ER", DepartmentKind.CLINICAL),
    ("Medicine", "MED", DepartmentKind.CLINICAL),
    ("Surgery", "SURG", DepartmentKind.CLINICAL),
    ("Paediatrics", "PAED", DepartmentKind.CLINICAL),
    ("Obstetrics & gynaecology", "OBGY", DepartmentKind.CLINICAL),
    ("Orthopaedics", "ORTH", DepartmentKind.CLINICAL),
    ("Cardiology", "CARD", DepartmentKind.CLINICAL),
    ("Laboratory", "LAB", DepartmentKind.DIAGNOSTIC),
    ("Radiology", "RAD", DepartmentKind.DIAGNOSTIC),
    ("Pharmacy", "PHAR", DepartmentKind.SUPPORT),
    ("Administration", "ADMIN", DepartmentKind.ADMIN),
]

DEMO_DESIGNATIONS = [
    ("Consultant", "CONS", 10),
    ("Registrar", "REG", 20),
    ("Medical Officer", "MO", 30),
    ("Senior Staff Nurse", "SSN", 40),
    ("Staff Nurse", "SN", 50),
    ("Lab Technologist", "LT", 60),
    ("Pharmacist", "PH", 60),
    ("Receptionist", "RCP", 70),
    ("Ward Boy", "WB", 80),
]

DEMO_SHIFTS = [
    ("Morning", "AM", "07:00", "15:00"),
    ("Evening", "PM", "15:00", "23:00"),
    ("Night", "NT", "23:00", "07:00"),
]

#: (ward name, code, gender, room count, beds per room, bed type code)
DEMO_WARDS = [
    ("General Male Ward", "GMW", WardGender.MALE, 4, 6, "GEN"),
    ("General Female Ward", "GFW", WardGender.FEMALE, 4, 6, "GEN"),
    ("Private Cabins", "CAB", WardGender.MIXED, 8, 1, "CAB"),
    ("Intensive Care", "ICU", WardGender.MIXED, 1, 8, "ICU"),
    ("Paediatric Ward", "PED", WardGender.CHILD, 2, 5, "GEN"),
]

#: (bed type name, code, daily charge)
DEMO_BED_TYPES = [
    ("General bed", "GEN", Decimal("1200.00")),
    ("Cabin", "CAB", Decimal("4500.00")),
    ("ICU bed", "ICU", Decimal("12000.00")),
]

#: (service name, code, category code, price)
DEMO_SERVICES = [
    ("New consultation", "CONS-NEW", "CONS", Decimal("800.00")),
    ("Follow-up consultation", "CONS-FUP", "CONS", Decimal("500.00")),
    ("Emergency consultation", "CONS-ER", "CONS", Decimal("1200.00")),
    ("Complete blood count", "LAB-CBC", "LAB", Decimal("450.00")),
    ("Blood glucose (fasting)", "LAB-FBS", "LAB", Decimal("200.00")),
    ("Liver function test", "LAB-LFT", "LAB", Decimal("1100.00")),
    ("Urine routine examination", "LAB-URE", "LAB", Decimal("300.00")),
    ("Chest X-ray", "RAD-CXR", "RAD", Decimal("700.00")),
    ("Ultrasound, whole abdomen", "RAD-USG", "RAD", Decimal("1500.00")),
    ("ECG", "RAD-ECG", "RAD", Decimal("400.00")),
    ("Dressing, small", "PROC-DRS", "PROC", Decimal("250.00")),
    ("Nebulisation", "PROC-NEB", "PROC", Decimal("300.00")),
    ("Nursing care, per day", "NURS-DAY", "NURS", Decimal("600.00")),
]


class Command(BaseCommand):
    help = "Seed a hospital's master data. Use --demo for a fully furnished example."

    def add_arguments(self, parser):
        parser.add_argument("slug", help="The hospital's slug.")
        parser.add_argument("--demo", action="store_true", help="Also add demo departments, wards and beds.")

    def handle(self, *args, **options):
        tenant = Tenant.objects.filter(slug=options["slug"]).first()
        if tenant is None:
            raise CommandError(f"No hospital with slug '{options['slug']}'.")

        made = ensure_default_masters(tenant)
        if ensure_default_imaging(tenant):
            made["imaging lists"] = 1
        branch = ensure_main_branch(tenant)
        if ensure_default_store(tenant, branch):
            made["stores"] = 2
        if ensure_default_theatre(tenant, branch):
            made["theatre lists"] = 1
        if ensure_default_storeroom(tenant, branch):
            made["storerooms"] = 1
        if ensure_default_asset_categories(tenant):
            made["asset lists"] = 1
        if ensure_default_components(tenant):
            made["blood components"] = 1
        if ensure_default_leave_and_pay(tenant):
            made["leave and pay lists"] = 1
        added = ", ".join(f"{count} {name}" for name, count in made.items() if count)
        self.stdout.write(f"Starter lists: {added}" if added else "Starter lists already in place.")

        if not options["demo"]:
            self.stdout.write(self.style.SUCCESS(f"{tenant.name} is ready."))
            return

        with tenant_context(tenant):
            self._demo(tenant, branch)
        self.stdout.write(self.style.SUCCESS(f"{tenant.name} furnished with demo master data."))

    def _demo(self, tenant, branch):
        for name, code, kind in DEMO_DEPARTMENTS:
            Department.objects.get_or_create(
                tenant=tenant, branch=branch, code=code, defaults={"name": name, "kind": kind}
            )
        for name, code, rank in DEMO_DESIGNATIONS:
            Designation.objects.get_or_create(tenant=tenant, code=code, defaults={"name": name, "rank": rank})
        for name, code, start, end in DEMO_SHIFTS:
            Shift.objects.get_or_create(
                tenant=tenant,
                code=code,
                defaults={"name": name, "starts_at": start, "ends_at": end, "branch": branch},
            )

        categories = {c.code: c for c in ServiceCategory.objects.all()}
        services = {}
        for name, code, category_code, price in DEMO_SERVICES:
            category = categories.get(category_code)
            if category is None:
                continue
            services[code], _ = Service.objects.get_or_create(
                tenant=tenant,
                code=code,
                defaults={"name": name, "category": category, "base_price": price},
            )

        accommodation = categories.get("ACCOM")
        bed_types = {}
        for name, code, price in DEMO_BED_TYPES:
            charge, _ = Service.objects.get_or_create(
                tenant=tenant,
                code=f"ACC-{code}",
                defaults={
                    "name": f"{name}, per day",
                    "category": accommodation,
                    "base_price": price,
                },
            )
            bed_types[code], _ = BedType.objects.get_or_create(
                tenant=tenant, code=code, defaults={"name": name, "service": charge}
            )

        block, _ = Block.objects.get_or_create(
            tenant=tenant, branch=branch, code="MAIN", defaults={"name": "Main Block"}
        )
        floors = {}
        for level, label in [(0, "Ground"), (1, "First"), (2, "Second")]:
            floors[level], _ = Floor.objects.get_or_create(
                tenant=tenant, block=block, level=level, defaults={"name": label}
            )

        for index, (name, code, gender, rooms, per_room, bed_code) in enumerate(DEMO_WARDS):
            floor = floors[min(1 + index // 2, 2)]
            ward, _ = Ward.objects.get_or_create(
                tenant=tenant, code=code, defaults={"name": name, "floor": floor, "gender": gender}
            )
            for room_index in range(1, rooms + 1):
                number = f"{code}-{room_index:02d}"
                room, _ = Room.objects.get_or_create(
                    tenant=tenant, ward=ward, number=number, defaults={"has_attached_bath": bed_code == "CAB"}
                )
                for bed_index in range(1, per_room + 1):
                    Bed.objects.get_or_create(
                        tenant=tenant,
                        room=room,
                        number=f"{number}/{bed_index}",
                        defaults={"bed_type": bed_types[bed_code]},
                    )
