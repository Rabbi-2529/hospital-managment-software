"""Demo hospitals, furnished: staff, patients, a month of clinics, lab orders, bills and stock.

    manage.py seed_demo --tenants 3
    manage.py seed_demo --tenants 1 --patients 100 --staff 15   # quicker
    manage.py seed_demo --into igl --patients 150 --staff 20     # fill a hospital that exists

Each hospital gets its own palette and a logo drawn here. Everything goes through the same
services the app uses, so the numbers, the books and the reports agree with each other. Run it
on a demo or development database, never on a live one: it adds people who do not exist.
The demo administrators' sign-in addresses are printed; their password is the one given with
--password, or a fresh one printed once.
"""

import io
import random
import secrets
from datetime import timedelta
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.audit import capture
from apps.core.tenancy import tenant_context
from apps.tenants.demo_sections import DemoSections
from apps.tenants.models import Tenant

HOSPITALS = [
    ("Lakeview General Hospital", "lakeview", "clinical-teal", "#0f766e"),
    ("Green Valley Medical Centre", "greenvalley", "emerald-care", "#047857"),
    ("Sunrise Specialist Hospital", "sunrise", "sunset", "#c2410c"),
    ("Riverbank Children's Hospital", "riverbank", "medical-blue", "#1d4ed8"),
    ("Hilltop Heart Institute", "hilltop", "crimson", "#b91c1c"),
]
FIRST_F = [
    "Rahima",
    "Fatema",
    "Nusrat",
    "Sadia",
    "Ayesha",
    "Tania",
    "Shirin",
    "Laila",
    "Mitu",
    "Rupa",
    "Jannat",
]
FIRST_M = ["Rahim", "Karim", "Hasan", "Arif", "Sohel", "Tanvir", "Rafiq", "Imran", "Jamal", "Nayeem", "Fahim"]
LAST = [
    "Khatun",
    "Begum",
    "Hossain",
    "Rahman",
    "Islam",
    "Ahmed",
    "Chowdhury",
    "Sarker",
    "Uddin",
    "Akter",
    "Mia",
]
STAFF_ROLES = [
    ("Doctor", 8),
    ("Nurse", 10),
    ("Receptionist", 4),
    ("Cashier", 3),
    ("Lab Technician", 3),
    ("Pharmacist", 3),
    ("Accountant", 2),
    ("Radiographer", 2),
    ("HR", 1),
    ("Inventory Manager", 1),
]
LAB_TESTS = [
    ("Complete blood count", "CBC", "600"),
    ("Random blood sugar", "RBS", "200"),
    ("Lipid profile", "LIPID", "1200"),
    ("Serum creatinine", "CREAT", "500"),
    ("Urine routine", "URINE", "300"),
    ("Thyroid (TSH)", "TSH", "900"),
]
MEDICINES = [
    ("Napa", "Paracetamol", "500 mg", "2.00"),
    ("Seclo", "Omeprazole", "20 mg", "7.00"),
    ("Monas", "Montelukast", "10 mg", "16.00"),
    ("Fexo", "Fexofenadine", "120 mg", "9.00"),
    ("Azithrocin", "Azithromycin", "500 mg", "40.00"),
    ("Losectil", "Omeprazole", "20 mg", "6.00"),
    ("Amdocal", "Amlodipine", "5 mg", "5.00"),
    ("Metfo", "Metformin", "500 mg", "4.00"),
    ("Ceftron", "Ceftriaxone", "1 g", "190.00"),
    ("Alatrol", "Cetirizine", "10 mg", "3.00"),
]


def logo(colour, letters):
    """A round badge with the hospital's initials: no file to download, nothing to license."""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((8, 8, 248, 248), fill=colour)
    try:
        font = ImageFont.load_default(size=110)
    except TypeError:
        font = ImageFont.load_default()
    box = draw.textbbox((0, 0), letters, font=font)
    draw.text(
        ((256 - box[2] + box[0]) / 2, (256 - box[3] + box[1]) / 2 - box[1]), letters, fill="white", font=font
    )
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


class Command(DemoSections, BaseCommand):
    help = "Create furnished demo hospitals: records in every menu."

    def add_arguments(self, parser):
        parser.add_argument("--tenants", type=int, default=3, help=f"How many, up to {len(HOSPITALS)}.")
        parser.add_argument("--staff", type=int, default=40)
        parser.add_argument("--patients", type=int, default=500)
        parser.add_argument("--days", type=int, default=30, help="How many days of clinics behind today.")
        parser.add_argument("--password", help="For every demo sign-in. Default: a fresh one, printed once.")
        parser.add_argument("--seed", type=int, default=23, help="The same seed makes the same people.")
        parser.add_argument(
            "--into",
            metavar="SLUG",
            help="Fill this existing hospital with demo records instead of making new demo hospitals.",
        )

    def handle(self, *args, **options):
        if not 1 <= options["tenants"] <= len(HOSPITALS):
            raise CommandError(f"--tenants must be between 1 and {len(HOSPITALS)}.")
        self.random = random.Random(options["seed"])
        self.verbosity = options["verbosity"]
        self.failed = []
        password = options["password"] or secrets.token_urlsafe(12)
        if options["into"]:
            self.fill_existing(options["into"], options, password)
            return
        call_command("seed_plans", verbosity=0)
        for name, slug, palette, colour in HOSPITALS[: options["tenants"]]:
            if Tenant.objects.filter(slug=slug).exists():
                self.stdout.write(f"{name} is already here: left as it is.")
                continue
            with capture.paused(), transaction.atomic():
                tenant, admin = self.hospital(name, slug, palette, colour, password)
                with tenant_context(tenant):
                    self.furnish(tenant, admin, options, password)
            self.stdout.write(self.style.SUCCESS(f"{name}: sign in at admin@{slug}.demo"))
        if not options["password"]:
            self.stdout.write(f"Password for every demo sign-in: {password}")
        self.report_failures()

    def report_failures(self):
        if self.failed:
            self.stderr.write(
                "Some menus were not filled: " + ", ".join(self.failed) + ". Run again with -v 2 to see why."
            )

    def fill_existing(self, slug, options, password):
        """Demo records in a hospital somebody already made: the staff it adds sign in with
        `<role><n>@<slug>.demo` and one shared password; its own administrator is left alone.

        Safe to run again: staff and patients already added are used as they are, and every
        menu that already has records is left alone, so a second run only fills the gaps."""
        tenant = Tenant.objects.filter(slug=slug).first()
        if tenant is None:
            raise CommandError(f"No hospital with the address {slug!r}.")
        User = get_user_model()
        again = User.objects.filter(tenant=tenant, email__iendswith=f"@{slug}.demo").exists()
        admin = (
            User.objects.filter(tenant=tenant, is_active=True, roles__name="Hospital Admin")
            .order_by("pk")
            .first()
            or User.objects.filter(tenant=tenant, is_active=True).order_by("pk").first()
        )
        if admin is None:
            raise CommandError(f"{tenant.name} has no active account to record the demo work under.")
        call_command("seed_masters", slug, "--demo", verbosity=0)
        with capture.paused(), transaction.atomic(), tenant_context(tenant):
            self.furnish(tenant, admin, options, password, again=again)
        self.stdout.write(self.style.SUCCESS(f"{tenant.name}: demo records added."))
        if again:
            self.stdout.write("The demo staff added last time keep their sign-ins and password.")
        else:
            self.stdout.write(f"Demo staff sign in as e.g. doctor1@{slug}.demo, cashier...@{slug}.demo")
            if not options["password"]:
                self.stdout.write(f"Password for every demo staff sign-in: {password}")
        self.report_failures()

    # ------------------------------------------------------------------------ hospital

    def hospital(self, name, slug, palette, colour, password):
        from apps.branding.services import get_site_identity
        from apps.tenants.services import provision_hospital

        tenant, admin = provision_hospital(
            name=name,
            slug=slug,
            admin_email=f"admin@{slug}.demo",
            admin_name=f"{name.split()[0]} Admin",
            admin_password=password,
            palette=palette,
            phone="+8801700000000",
            address="Dhaka",
        )
        tenant.paid_until = timezone.localdate() + timedelta(days=365)
        tenant.save()
        call_command("seed_masters", slug, "--demo", verbosity=0)
        initials = "".join(word[0] for word in name.split()[:2]).upper()
        with tenant_context(tenant):
            identity = get_site_identity(tenant)
            identity.logo_icon.save(f"{slug}-icon.png", ContentFile(logo(colour, initials)), save=False)
            identity.logo_light.save(f"{slug}-logo.png", ContentFile(logo(colour, initials)), save=False)
            identity.save()
        return tenant, admin

    def name(self):
        gender = self.random.choice(["female", "male"])
        first = self.random.choice(FIRST_F if gender == "female" else FIRST_M)
        return f"{first} {self.random.choice(LAST)}", gender

    def furnish(self, tenant, admin, options, password, again=False):
        from apps.appointments.models import Appointment
        from apps.billing.models import Bill
        from apps.lab.models import LabOrder
        from apps.masters.models import Branch, Medicine
        from apps.patients.models import Patient
        from apps.staff.models import Doctor

        branch = Branch.objects.filter(tenant=tenant).order_by("pk").first()
        first_message = self.last_message()
        if again:
            doctors = list(Doctor.objects.filter(user__is_active=True).order_by("pk"))
            cashier = (
                get_user_model()
                .objects.filter(tenant=tenant, is_active=True, roles__name="Cashier")
                .order_by("pk")
                .first()
            )
            self.stdout.write("  Staff: the demo staff from last time")
        else:
            doctors, cashier = self.people(tenant, branch, options["staff"], password)
        patients = list(Patient.objects.filter(is_deceased=False).order_by("pk"))
        if len(patients) < 20:
            patients += self.patients(tenant, branch, options["patients"], admin)
        if not Appointment.objects.exists():
            self.clinics(tenant, branch, doctors, patients, options["days"])
        if not LabOrder.objects.exists():
            self.lab(tenant, branch, doctors, patients)
        if not Bill.objects.exists():
            self.bills(tenant, branch, patients, cashier or admin)
        if not Medicine.objects.exists():
            self.stock(tenant, branch)
        self.stdout.write(
            f"  {len(patients)} patients, {len(doctors)} doctors, clinics, lab, bills and stock"
        )
        self.furnish_more(tenant, branch, admin)
        held = self.hold_messages(first_message)
        if held:
            self.stdout.write(f"  {held} messages the demo caused were stopped: nothing was sent")

    # ------------------------------------------------------------------------- staff

    def people(self, tenant, branch, how_many, password):
        from apps.accounts.models import Role
        from apps.staff.models import Doctor

        User = get_user_model()
        roles = {role.name: role for role in Role.objects.filter(tenant=tenant)}
        # Round by round, so even a short staff list has one of every role.
        plan = [name for rnd in range(max(c for _, c in STAFF_ROLES)) for name, c in STAFF_ROLES if rnd < c]
        doctors, cashier = [], None
        for n in range(max(how_many - 1, 0)):
            role_name = plan[n % len(plan)]
            full_name, _gender = self.name()
            title = "Dr. " if role_name == "Doctor" else ""
            user = User.objects.create_user(
                email=f"{role_name.lower().replace(' ', '')}{n + 1}@{tenant.slug}.demo",
                password=password,
                full_name=f"{title}{full_name}",
                tenant=tenant,
            )
            if role_name in roles:
                user.roles.add(roles[role_name])
            if role_name == "Doctor":
                doctors.append(
                    Doctor.objects.create(
                        tenant=tenant,
                        user=user,
                        code=f"D{len(doctors) + 1:03d}",
                        registration_no=f"BMDC-{self.random.randint(10000, 99999)}",
                        consultation_fee=D(self.random.choice(["500", "700", "800", "1000"])),
                        followup_fee=D("400"),
                    )
                )
            if role_name == "Cashier" and cashier is None:
                cashier = user
        return doctors, cashier

    def patients(self, tenant, branch, how_many, admin):
        from apps.patients.services import register_patient

        made = []
        today = timezone.localdate()
        for _n in range(how_many):
            full_name, gender = self.name()
            made.append(
                register_patient(
                    tenant=tenant,
                    branch=branch,
                    actor=admin,
                    full_name=full_name,
                    gender=gender,
                    phone=f"+88017{self.random.randint(10000000, 99999999)}",
                    date_of_birth=today - timedelta(days=self.random.randint(365, 365 * 85)),
                )
            )
        return made

    # ------------------------------------------------------------------------ clinics

    def clinics(self, tenant, branch, doctors, patients, days):
        from apps.appointments.models import Appointment, AppointmentStatus

        if not doctors:
            return
        now = timezone.localtime()
        for back in range(days, -8, -1):
            day = (now - timedelta(days=back)).replace(hour=9, minute=0, second=0, microsecond=0)
            if day.weekday() == 4:  # Friday
                continue
            for doctor in doctors:
                for slot in range(self.random.randint(2, 6)):
                    start = day + timedelta(minutes=15 * slot)
                    if back > 0:
                        status = self.random.choices(
                            [
                                AppointmentStatus.COMPLETED,
                                AppointmentStatus.NO_SHOW,
                                AppointmentStatus.CANCELLED,
                            ],
                            [85, 10, 5],
                        )[0]
                    else:
                        status = AppointmentStatus.BOOKED
                    Appointment.objects.create(
                        tenant=tenant,
                        patient=self.random.choice(patients),
                        doctor=doctor,
                        branch=branch,
                        start_at=start,
                        end_at=start + timedelta(minutes=15),
                        status=status,
                        fee=doctor.consultation_fee,
                        completed_at=(
                            start + timedelta(minutes=12) if status == AppointmentStatus.COMPLETED else None
                        ),
                    )

    def lab(self, tenant, branch, doctors, patients):
        from apps.lab import services as lab
        from apps.lab.models import LabSection, LabTest
        from apps.masters.models import Service, ServiceCategory

        tests = list(LabTest.objects.all()[:10])
        if not tests:
            category, _ = ServiceCategory.objects.get_or_create(
                tenant=tenant, code="LABX", defaults={"name": "Laboratory"}
            )
            section, _ = LabSection.objects.get_or_create(
                tenant=tenant, code="BIO", defaults={"name": "Biochemistry"}
            )
            for name, code, price in LAB_TESTS:
                service, _ = Service.objects.get_or_create(
                    tenant=tenant,
                    code=f"LAB-{code}",
                    defaults={"name": name, "category": category, "base_price": D(price)},
                )
                tests.append(
                    LabTest.objects.create(
                        tenant=tenant,
                        name=name,
                        code=code,
                        section=section,
                        service=service,
                        specimen="blood",
                        turnaround_hours=6,
                    )
                )
        for patient in self.random.sample(patients, min(len(patients), max(len(patients) // 5, 1))):
            chosen = self.random.sample(tests, self.random.randint(1, min(3, len(tests))))
            lab.place_order(
                tenant=tenant,
                patient=patient,
                branch=branch,
                tests=chosen,
                doctor=self.random.choice(doctors) if doctors else None,
            )
        return tests

    def bills(self, tenant, branch, patients, cashier):
        from apps.billing import cash, ledger
        from apps.masters.models import PaymentMode, Service

        services = list(Service.objects.filter(base_price__gt=0).exclude(code__startswith="ACC-")[:20])
        modes = list(PaymentMode.objects.exclude(kind="credit")[:3])
        if not services or not modes:
            return
        cash.open_shift(user=cashier, branch=branch, opening_cash=D("2000"), counter="Front desk")
        for patient in self.random.sample(patients, min(len(patients), max(len(patients) // 3, 1))):
            bill = ledger.open_bill(patient, branch=branch, actor=cashier)
            for service in self.random.sample(services, self.random.randint(1, 3)):
                bill = ledger.add_service(bill, service=service, actor=cashier)
            share = self.random.choice([D("1"), D("1"), D("0.5")])
            bill = ledger.issue(bill, actor=cashier)
            amount = (bill.total * share).quantize(D("1"))
            if amount > 0:
                cash.take_payment(
                    bill,
                    [
                        {
                            "mode": self.random.choice(modes),
                            "amount": amount,
                            "reference": f"DEMO{bill.pk:06d}",
                        }
                    ],
                    actor=cashier,
                )

    def stock(self, tenant, branch):
        from apps.masters.models import Medicine
        from apps.pharmacy import stock
        from apps.pharmacy.models import Store, Supplier

        stock.ensure_default_store(tenant, branch)
        store = Store.objects.get(code="MAIN")
        supplier = Supplier.objects.create(tenant=tenant, name="Square Pharmaceuticals", credit_days=30)
        today = timezone.localdate()
        for brand, generic, strength, price in MEDICINES:
            medicine = Medicine.objects.create(
                tenant=tenant,
                brand_name=brand,
                generic_name=generic,
                strength=strength,
                dose_form="tablet",
                units_per_pack=10,
            )
            stock.add_opening_stock(
                store,
                medicine=medicine,
                batch_no=f"{brand[:3].upper()}{self.random.randint(100, 999)}",
                expires_on=today + timedelta(days=self.random.randint(120, 700)),
                units=self.random.randint(200, 2000),
                sale_price=D(price),
                unit_cost=(D(price) * D("0.7")).quantize(D("0.01")),
                supplier=supplier,
            )
