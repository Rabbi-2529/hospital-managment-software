"""Phase 6 -- the master data every clinical and financial module reads.

Three groups live here:

* **Organisation** -- branch, department, designation, shift, holiday. A tenant is a
  hospital *group*; a branch is a site you can walk into. Almost everything later is
  recorded against a branch.
* **Estate** -- block, floor, ward, room, bed. A strict chain, so a bed always knows
  which building it is in without five nullable shortcuts.
* **Catalogue and finance** -- services and their per-branch price list, taxes,
  discount reasons, payment modes, units, medicine categories, and the document
  numbering series that gives out MRNs and invoice numbers.

One pricing mechanism, on purpose: a bed's daily charge is a `Service` like any other,
so the per-branch price list is the only place a price is kept. A `daily_rate` column
on `BedType` as well would be a second source of truth, and the two would disagree
within a month.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import (
    SoftDeleteMixin,
    TenantManager,
    TenantOwnedModel,
    TenantQuerySet,
    TimeStampedModel,
)
from apps.core.tenancy import tenant_context

# --------------------------------------------------------------------------- choices


class DepartmentKind(models.TextChoices):
    CLINICAL = "clinical", _("Clinical")
    DIAGNOSTIC = "diagnostic", _("Diagnostic")
    SUPPORT = "support", _("Support")
    ADMIN = "admin", _("Administrative")


class WardGender(models.TextChoices):
    MALE = "male", _("Male")
    FEMALE = "female", _("Female")
    MIXED = "mixed", _("Mixed")
    CHILD = "child", _("Paediatric")


class BedStatus(models.TextChoices):
    VACANT = "vacant", _("Vacant")
    OCCUPIED = "occupied", _("Occupied")
    RESERVED = "reserved", _("Reserved")
    CLEANING = "cleaning", _("Being cleaned")
    BLOCKED = "blocked", _("Out of service")


class ServiceKind(models.TextChoices):
    CONSULTATION = "consultation", _("Consultation")
    PROCEDURE = "procedure", _("Procedure")
    INVESTIGATION = "investigation", _("Investigation")
    ACCOMMODATION = "accommodation", _("Bed & accommodation")
    PACKAGE = "package", _("Package")
    OTHER = "other", _("Other")


class PaymentKind(models.TextChoices):
    CASH = "cash", _("Cash")
    CARD = "card", _("Card")
    MOBILE = "mobile", _("Mobile banking")
    BANK = "bank", _("Bank transfer")
    CHEQUE = "cheque", _("Cheque")
    CREDIT = "credit", _("On credit")


class ResetCycle(models.TextChoices):
    NEVER = "never", _("Never")
    YEARLY = "yearly", _("Every year")
    MONTHLY = "monthly", _("Every month")


# --------------------------------------------------------------------- organisation


class ActiveQuerySet(TenantQuerySet):
    """Adds `.active()` while keeping everything `TenantQuerySet` gives us.

    It has to build on `TenantQuerySet`, and the managers below on `TenantManager`:
    assigning a plain `models.Manager` to `objects` silently replaces the fail-closed
    tenant filter, which is the one thing in this project that must never be optional.
    """

    def active(self):
        return self.filter(is_active=True)


class BranchQuerySet(ActiveQuerySet):
    def alive(self):
        return self.filter(is_deleted=False)

    def usable(self):
        return self.alive().active()


class Branch(SoftDeleteMixin, TenantOwnedModel):
    """One site of the hospital group: a building people walk into.

    Soft-deleted rather than deleted. A branch is referenced by every admission, bill
    and prescription ever raised there, and a hospital that closes a site still has to
    be able to read its own history.
    """

    name = models.CharField(_("name"), max_length=150)
    code = models.CharField(
        _("code"),
        max_length=10,
        help_text=_("Short code used in document numbers, e.g. DHK."),
    )
    is_main = models.BooleanField(
        _("main branch"),
        default=False,
        help_text=_("The branch people land on when they have not chosen one."),
    )
    phone = models.CharField(_("phone"), max_length=30, blank=True)
    email = models.EmailField(_("email"), blank=True)
    address = models.TextField(_("address"), blank=True)
    city = models.CharField(_("city"), max_length=80, blank=True)
    district = models.CharField(_("district"), max_length=80, blank=True)
    licence_no = models.CharField(_("licence number"), max_length=60, blank=True)
    opened_on = models.DateField(_("opened on"), null=True, blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(BranchQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-is_main", "name"]
        verbose_name = _("branch")
        verbose_name_plural = _("branches")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_branch_code_per_tenant"),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self._state.adding:
            from apps.licensing.state import validate_room

            validate_room("branches")

    def save(self, *args, **kwargs):
        self.code = (self.code or "").strip().upper()
        super().save(*args, **kwargs)
        if self.is_main:
            # Exactly one main branch. Enforced here rather than by a constraint: a
            # partial unique index would reject the save instead of moving the flag,
            # which is never what the person ticking the box meant.
            type(self).objects.filter(tenant_id=self.tenant_id, is_main=True).exclude(pk=self.pk).update(
                is_main=False
            )


class Department(TenantOwnedModel):
    """A unit within one branch.

    Per branch, not per hospital group: two sites each have their own Cardiology, with
    their own staff, rooms and rota. Sharing one row across sites would make every
    later screen ask "which site's Cardiology?" and have no answer.
    """

    branch = models.ForeignKey(Branch, on_delete=models.PROTECT, related_name="departments")
    name = models.CharField(_("name"), max_length=120)
    code = models.CharField(_("code"), max_length=15)
    kind = models.CharField(
        _("kind"), max_length=12, choices=DepartmentKind.choices, default=DepartmentKind.CLINICAL
    )
    head = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="headed_departments",
        verbose_name=_("head of department"),
    )
    phone_extension = models.CharField(_("extension"), max_length=10, blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["branch__name", "name"]
        verbose_name = _("department")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "branch", "code"], name="uniq_department_code_per_branch"
            ),
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        self.code = (self.code or "").strip().upper()
        super().save(*args, **kwargs)


class Designation(TenantOwnedModel):
    """A job title. Used by staff records and the duty roster from Phase 8."""

    name = models.CharField(_("name"), max_length=100)
    code = models.CharField(_("code"), max_length=15)
    rank = models.PositiveSmallIntegerField(
        _("rank"), default=50, help_text=_("Lower sorts first. Used for seniority ordering.")
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["rank", "name"]
        verbose_name = _("designation")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_designation_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class Shift(TenantOwnedModel):
    """A working period. Crosses midnight when `ends_at` is at or before `starts_at`."""

    branch = models.ForeignKey(Branch, on_delete=models.CASCADE, related_name="shifts", null=True, blank=True)
    name = models.CharField(_("name"), max_length=60)
    code = models.CharField(_("code"), max_length=10)
    starts_at = models.TimeField(_("starts"))
    ends_at = models.TimeField(_("ends"))
    grace_minutes = models.PositiveSmallIntegerField(_("grace (minutes)"), default=0)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["starts_at", "name"]
        verbose_name = _("shift")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_shift_code_per_tenant"),
        ]

    def __str__(self):
        return self.name

    @property
    def crosses_midnight(self):
        return self.ends_at <= self.starts_at

    @property
    def length(self):
        """How long the shift runs, as a timedelta, night shifts included."""
        start = datetime.combine(date.min, self.starts_at)
        end = datetime.combine(date.min, self.ends_at)
        if self.crosses_midnight:
            end += timedelta(days=1)
        return end - start


class Holiday(TenantOwnedModel):
    """A non-working day. A null branch means the whole hospital group."""

    branch = models.ForeignKey(
        Branch, on_delete=models.CASCADE, related_name="holidays", null=True, blank=True
    )
    name = models.CharField(_("name"), max_length=120)
    day = models.DateField(_("date"))
    repeats_yearly = models.BooleanField(
        _("repeats every year"),
        default=False,
        help_text=_("For fixed-date holidays. Moveable feasts need a row per year."),
    )
    note = models.CharField(_("note"), max_length=200, blank=True)

    class Meta:
        ordering = ["day"]
        verbose_name = _("holiday")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "branch", "day", "name"], name="uniq_holiday_per_branch_day"
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.day:%d %b %Y})"

    @classmethod
    def falls_on(cls, day, branch=None):
        """Every holiday that applies to `day` at `branch`, yearly repeats included."""
        scope = models.Q(branch__isnull=True)
        if branch is not None:
            scope |= models.Q(branch=branch)
        exact = models.Q(day=day)
        recurring = models.Q(repeats_yearly=True, day__month=day.month, day__day=day.day)
        return cls.objects.filter(scope).filter(exact | recurring)


# ---------------------------------------------------------------------------- estate


class Block(TenantOwnedModel):
    """A building on a branch's site."""

    branch = models.ForeignKey(Branch, on_delete=models.PROTECT, related_name="blocks")
    name = models.CharField(_("name"), max_length=100)
    code = models.CharField(_("code"), max_length=10)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["branch__name", "name"]
        verbose_name = _("block")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "branch", "code"], name="uniq_block_code_per_branch"),
        ]

    def __str__(self):
        return self.name


class Floor(TenantOwnedModel):
    block = models.ForeignKey(Block, on_delete=models.PROTECT, related_name="floors")
    name = models.CharField(_("name"), max_length=60, help_text=_("e.g. Ground, First, Second."))
    level = models.SmallIntegerField(
        _("level"), default=0, help_text=_("0 is ground. Basements are negative.")
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["block__name", "level"]
        verbose_name = _("floor")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "block", "level"], name="uniq_floor_level_per_block"),
        ]

    def __str__(self):
        return f"{self.block.name} -- {self.name}"

    @property
    def branch_id(self):
        return self.block.branch_id


class Ward(TenantOwnedModel):
    floor = models.ForeignKey(Floor, on_delete=models.PROTECT, related_name="wards")
    department = models.ForeignKey(
        Department, on_delete=models.SET_NULL, null=True, blank=True, related_name="wards"
    )
    name = models.CharField(_("name"), max_length=100)
    code = models.CharField(_("code"), max_length=15)
    gender = models.CharField(
        _("admits"), max_length=10, choices=WardGender.choices, default=WardGender.MIXED
    )
    phone_extension = models.CharField(_("extension"), max_length=10, blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("ward")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_ward_code_per_tenant"),
        ]

    def __str__(self):
        return self.name

    @property
    def bed_count(self):
        return Bed.objects.filter(room__ward=self).count()


class Room(TenantOwnedModel):
    ward = models.ForeignKey(Ward, on_delete=models.PROTECT, related_name="rooms")
    number = models.CharField(_("room number"), max_length=20)
    name = models.CharField(_("name"), max_length=80, blank=True)
    has_attached_bath = models.BooleanField(_("attached bathroom"), default=False)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["ward__name", "number"]
        verbose_name = _("room")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "ward", "number"], name="uniq_room_number_per_ward"),
        ]

    def __str__(self):
        return self.name or self.number


class BedType(TenantOwnedModel):
    """A class of bed: general, cabin, ICU.

    The daily charge is a `Service`, not a column here, so the per-branch price list is
    the only place any price lives. One mechanism, one answer.
    """

    name = models.CharField(_("name"), max_length=80)
    code = models.CharField(_("code"), max_length=15)
    service = models.ForeignKey(
        "masters.Service",
        on_delete=models.PROTECT,
        related_name="bed_types",
        verbose_name=_("daily charge"),
        help_text=_("The billable service posted once a day while a bed of this type is occupied."),
    )
    nursing_service = models.ForeignKey(
        "masters.Service",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="nursing_bed_types",
        verbose_name=_("nursing charge"),
        help_text=_("Posted beside the bed each day. Blank when nursing is included in the bed."),
    )
    description = models.CharField(_("description"), max_length=200, blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("bed type")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_bedtype_code_per_tenant"),
        ]

    def __str__(self):
        return self.name

    def daily_rate(self, branch=None, on=None):
        return self.service.price_for(branch=branch, on=on)


class Bed(TenantOwnedModel):
    # PROTECT, not CASCADE: the estate is an inventory, and deleting a ward should not
    # silently take two dozen beds with it. The master delete screen catches the
    # refusal and tells the user what is still inside.
    room = models.ForeignKey(Room, on_delete=models.PROTECT, related_name="beds")
    bed_type = models.ForeignKey(BedType, on_delete=models.PROTECT, related_name="beds")
    number = models.CharField(_("bed number"), max_length=20)
    # Written only by apps.ipd.services, with the stay it describes. It lives here
    # because the bed is the thing that has a state, and the board reads it directly.
    status = models.CharField(_("status"), max_length=12, choices=BedStatus.choices, default=BedStatus.VACANT)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["room__ward__name", "room__number", "number"]
        verbose_name = _("bed")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "room", "number"], name="uniq_bed_number_per_room"),
        ]

    def __str__(self):
        return f"{self.room} / {self.number}"

    def clean(self):
        if not self.is_active and self.status == BedStatus.OCCUPIED:
            raise ValidationError({"is_active": _("Somebody is in this bed. Move them first.")})

    @property
    def is_free(self):
        return self.is_active and self.status == BedStatus.VACANT


# ---------------------------------------------------------- catalogue and finance


class Unit(TenantOwnedModel):
    """A unit of measure: tablet, bottle, ml, session."""

    name = models.CharField(_("name"), max_length=60)
    symbol = models.CharField(_("symbol"), max_length=15)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("unit")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "symbol"], name="uniq_unit_symbol_per_tenant"),
        ]

    def __str__(self):
        return self.symbol


class Tax(TenantOwnedModel):
    name = models.CharField(_("name"), max_length=60)
    rate = models.DecimalField(
        _("rate (%)"),
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("100"))],
    )
    is_inclusive = models.BooleanField(
        _("price includes this tax"),
        default=False,
        help_text=_("Tick when the listed price already contains the tax."),
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("tax")
        verbose_name_plural = _("taxes")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "name"], name="uniq_tax_name_per_tenant"),
        ]

    def __str__(self):
        return f"{self.name} ({self.rate}%)"

    def split(self, amount):
        """Return (net, tax) for `amount`, respecting whether the price includes tax."""
        amount = Decimal(amount)
        factor = self.rate / Decimal("100")
        if self.is_inclusive:
            net = (amount / (Decimal("1") + factor)).quantize(Decimal("0.01"))
            return net, (amount - net).quantize(Decimal("0.01"))
        return amount, (amount * factor).quantize(Decimal("0.01"))


class DiscountReason(TenantOwnedModel):
    """Why money was taken off a bill. Required so discounts can be audited."""

    name = models.CharField(_("reason"), max_length=100)
    code = models.CharField(_("code"), max_length=15)
    max_percent = models.DecimalField(
        _("maximum (%)"),
        max_digits=5,
        decimal_places=2,
        default=Decimal("100.00"),
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("100"))],
    )
    needs_approval = models.BooleanField(_("needs approval"), default=False)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("discount reason")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_discountreason_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class PaymentMode(TenantOwnedModel):
    """How a patient pays.

    Deliberately not `subscriptions.PaymentMethod`: that is a fixed enum for what the
    hospital pays *us*. This is a list each hospital edits -- "bKash", "Nagad", "City
    Bank POS" -- and it is read by patient billing from Phase 17.
    """

    name = models.CharField(_("name"), max_length=60)
    code = models.CharField(_("code"), max_length=15)
    kind = models.CharField(_("kind"), max_length=10, choices=PaymentKind.choices, default=PaymentKind.CASH)
    needs_reference = models.BooleanField(
        _("reference required"),
        default=False,
        help_text=_("Tick for cards and transfers, where a transaction number must be recorded."),
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("payment mode")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_paymentmode_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class PayerKind(models.TextChoices):
    INSURER = "insurer", _("Insurance company")
    TPA = "tpa", _("Administrator for insurers (TPA)")
    CORPORATE = "corporate", _("Employer or organisation")


class Payer(TenantOwnedModel):
    """Somebody other than the patient who pays the hospital.

    A master list, and not part of billing, because a policy recorded at registration
    has to name one long before there is a bill.
    """

    name = models.CharField(_("name"), max_length=150)
    code = models.CharField(_("code"), max_length=15)
    kind = models.CharField(_("kind"), max_length=10, choices=PayerKind.choices, default=PayerKind.INSURER)
    contact_name = models.CharField(_("contact"), max_length=100, blank=True)
    phone = models.CharField(_("phone"), max_length=30, blank=True)
    email = models.EmailField(_("email"), blank=True)
    address = models.CharField(_("address"), max_length=250, blank=True)
    credit_days = models.PositiveSmallIntegerField(
        _("days to pay"), default=30, help_text=_("After this a claim is listed as late.")
    )
    needs_preauth = models.BooleanField(
        _("has to agree beforehand"),
        default=False,
        help_text=_("Tick if they refuse claims they did not approve first."),
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("insurer or employer")
        verbose_name_plural = _("insurers and employers")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_payer_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class ServiceCategory(TenantOwnedModel):
    name = models.CharField(_("name"), max_length=100)
    code = models.CharField(_("code"), max_length=15)
    kind = models.CharField(_("kind"), max_length=15, choices=ServiceKind.choices, default=ServiceKind.OTHER)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("service category")
        verbose_name_plural = _("service categories")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_servicecategory_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class Service(TenantOwnedModel):
    """Anything that can appear as a line on a bill."""

    category = models.ForeignKey(ServiceCategory, on_delete=models.PROTECT, related_name="services")
    department = models.ForeignKey(
        Department, on_delete=models.SET_NULL, null=True, blank=True, related_name="services"
    )
    name = models.CharField(_("name"), max_length=150)
    code = models.CharField(_("code"), max_length=20)
    unit = models.ForeignKey(Unit, on_delete=models.SET_NULL, null=True, blank=True, related_name="services")
    tax = models.ForeignKey(Tax, on_delete=models.SET_NULL, null=True, blank=True, related_name="services")
    base_price = models.DecimalField(
        _("standard price"),
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0"))],
        help_text=_("Charged wherever a branch has no price of its own."),
    )
    is_taxable = models.BooleanField(_("taxable"), default=False)
    allow_discount = models.BooleanField(_("discount allowed"), default=True)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["category__name", "name"]
        verbose_name = _("service")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_service_code_per_tenant"),
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        self.code = (self.code or "").strip().upper()
        super().save(*args, **kwargs)

    def price_for(self, branch=None, on=None):
        """What this service costs at `branch` on `on`.

        The branch's own price wins when there is one in force, otherwise the standard
        price. Dated rows mean a price rise does not rewrite what last month's bills
        should have said.
        """
        if branch is None:
            return self.base_price
        on = on or timezone.localdate()
        row = self.prices.filter(branch=branch, effective_from__lte=on).order_by("-effective_from").first()
        return row.price if row else self.base_price


class ServicePrice(TenantOwnedModel):
    """One branch's price for one service, from a given date."""

    service = models.ForeignKey(Service, on_delete=models.CASCADE, related_name="prices")
    branch = models.ForeignKey(Branch, on_delete=models.CASCADE, related_name="service_prices")
    price = models.DecimalField(
        _("price"), max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0"))]
    )
    effective_from = models.DateField(_("in force from"), default=timezone.localdate)

    class Meta:
        ordering = ["service__name", "branch__name", "-effective_from"]
        verbose_name = _("branch price")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "service", "branch", "effective_from"],
                name="uniq_serviceprice_per_branch_date",
            ),
        ]

    def __str__(self):
        return f"{self.service} @ {self.branch}: {self.price}"


class MedicineCategory(TenantOwnedModel):
    """Grouping for the Phase 15 medicine master; defined here with the other lists."""

    name = models.CharField(_("name"), max_length=100)
    code = models.CharField(_("code"), max_length=15)
    parent = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="children"
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("medicine category")
        verbose_name_plural = _("medicine categories")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_medicinecategory_code_per_tenant"),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        parent = self.parent
        seen = {self.pk}
        while parent is not None:
            if parent.pk in seen:
                raise ValidationError({"parent": _("That would make the category its own parent.")})
            seen.add(parent.pk)
            parent = parent.parent


class DiagnosisQuerySet(models.QuerySet):
    def active(self):
        return self.filter(is_active=True)

    def billable(self):
        return self.active().filter(is_billable=True)


class Diagnosis(TimeStampedModel):
    """An ICD-10 code.

    Global, not per hospital, and therefore listed in TENANCY_EXEMPT_MODELS. ICD-10 is
    a published international standard: it is identical for every hospital, it runs to
    tens of thousands of rows, and copying it per tenant would multiply the same data
    by the number of customers for no gain. The platform imports it once.
    """

    code = models.CharField(_("ICD-10 code"), max_length=12, unique=True)
    title = models.CharField(_("title"), max_length=255)
    chapter = models.CharField(_("chapter"), max_length=120, blank=True)
    category = models.CharField(
        _("category"), max_length=12, blank=True, help_text=_("The three-character parent, e.g. J18.")
    )
    is_billable = models.BooleanField(
        _("billable"),
        default=True,
        help_text=_("Category headings are not codeable on their own."),
    )
    is_active = models.BooleanField(_("active"), default=True)

    # Deliberately NOT a TenantManager: ICD-10 is shared by every hospital (see
    # TENANCY_EXEMPT_MODELS), and a fail-closed tenant filter on a model with no
    # tenant column hides the whole catalogue whenever no tenant is active -- which
    # is how the importer came to load it twice.
    objects = models.Manager.from_queryset(DiagnosisQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["code"]
        verbose_name = _("diagnosis (ICD-10)")
        verbose_name_plural = _("diagnoses (ICD-10)")
        indexes = [models.Index(fields=["category"]), models.Index(fields=["title"])]

    def __str__(self):
        return f"{self.code} -- {self.title}"


# ------------------------------------------------------------- document numbering


class DocumentSeries(TenantOwnedModel):
    """Gives out MRNs, bill numbers and the rest, one at a time and never twice.

    A null branch is the hospital group's own series. Branch rows win when one exists,
    which is what a group wants when each site prints its own numbers.
    """

    #: Known series keys. Later phases add their own; the list is only for the picker.
    KEY_CHOICES = [
        ("mrn", _("Patient registration number (MRN)")),
        ("opd_visit", _("OPD visit")),
        ("ipd_admission", _("IPD admission")),
        ("opd_bill", _("OPD bill")),
        ("ipd_bill", _("IPD bill")),
        ("receipt", _("Payment receipt")),
        ("consultation", _("Consultation note")),
        ("lab_order", _("Lab order")),
        ("lab_sample", _("Lab sample barcode")),
        ("certificate", _("Medical certificate")),
        ("radiology_order", _("Radiology order")),
        ("prescription", _("Prescription")),
        ("death_certificate", _("Death certificate")),
        ("gate_pass", _("Gate pass")),
        ("purchase_order", _("Purchase order")),
        ("goods_receipt", _("Goods received note")),
        ("pharmacy_sale", _("Pharmacy sale")),
        ("pharmacy_return", _("Pharmacy return")),
        ("supplier_return", _("Return to supplier")),
        ("stock_transfer", _("Stock transfer")),
        ("surgery", _("Operation")),
        ("emergency_visit", _("Emergency visit")),
        ("medico_legal", _("Medico-legal case")),
        ("requisition", _("Requisition")),
        ("item_issue", _("Store issue note")),
        ("item_receipt", _("Store delivery")),
        ("stock_count", _("Stock count")),
        ("asset", _("Asset tag")),
        ("deposit", _("Deposit receipt")),
        ("refund", _("Refund voucher")),
        ("credit_note", _("Credit note")),
        ("claim", _("Insurance claim")),
        ("settlement", _("Settlement from an insurer")),
        ("cash_shift", _("Counter shift")),
        ("commission", _("Doctor's commission statement")),
        ("donor", _("Blood donor")),
        ("donation", _("Blood bag")),
        ("blood_request", _("Blood request")),
        ("blood_issue", _("Blood issue")),
        ("ambulance_trip", _("Ambulance trip")),
        ("employee", _("Employee number")),
        ("staff_loan", _("Staff loan or advance")),
        ("payroll", _("Payroll run")),
        ("payslip", _("Payslip")),
        ("pharmacy_due", _("Payment of a customer's dues")),
        ("quotation", _("Pharmacy quotation")),
        ("pharmacy_count", _("Pharmacy stock count")),
        ("stock_request", _("Pharmacy stock request")),
        ("journal", _("Journal entry")),
        ("expense", _("Expense voucher")),
        ("income", _("Income voucher")),
        ("fund_move", _("Money moved between accounts")),
    ]

    #: How each document is numbered until the hospital says otherwise. Applied when
    #: a hospital is created and again on first use, so one that predates a module
    #: still gets "LAB-2026-000001" and not a bare "000001" that could be anything.
    DEFAULTS = {
        "mrn": {"prefix": "MRN", "padding": 6},
        # Short, because it is printed as bars on a tube and read out over a bench.
        "lab_sample": {"prefix": "S", "padding": 6},
        # A tag outlives the year it was stuck on, so there is no year in it.
        "asset": {"prefix": "A", "padding": 5},
        # Printed as bars on a bag, like a tube.
        "donation": {"prefix": "B", "padding": 6},
        "donor": {"prefix": "D", "padding": 5},
        "employee": {"prefix": "E", "padding": 4},
        **{
            key: {"prefix": prefix, "padding": 6, "include_year": True, "reset_cycle": "yearly"}
            for key, prefix in {
                "opd_visit": "OPD",
                "ipd_admission": "IPD",
                "opd_bill": "OB",
                "ipd_bill": "IB",
                "receipt": "RC",
                "consultation": "CN",
                "prescription": "RX",
                "certificate": "MC",
                "lab_order": "LAB",
                "radiology_order": "IMG",
                "death_certificate": "DC",
                "gate_pass": "GP",
                "purchase_order": "PO",
                "goods_receipt": "GRN",
                "pharmacy_sale": "PS",
                "pharmacy_return": "PR",
                "supplier_return": "SR",
                "stock_transfer": "ST",
                "surgery": "OT",
                "emergency_visit": "ER",
                "medico_legal": "MLC",
                "requisition": "RQ",
                "item_issue": "IS",
                "item_receipt": "SD",
                "stock_count": "SC",
                "deposit": "DP",
                "refund": "RF",
                "credit_note": "CR",
                "claim": "CL",
                "settlement": "SET",
                "cash_shift": "SH",
                "commission": "COM",
                "blood_request": "BR",
                "blood_issue": "BI",
                "ambulance_trip": "AT",
                "staff_loan": "LN",
                "payroll": "PAY",
                "payslip": "SLIP",
                "pharmacy_due": "DUE",
                "quotation": "QT",
                "pharmacy_count": "PC",
                "stock_request": "SRQ",
                "journal": "JV",
                "expense": "EXP",
                "income": "INC",
                "fund_move": "FM",
            }.items()
        },
    }

    branch = models.ForeignKey(Branch, on_delete=models.CASCADE, related_name="series", null=True, blank=True)
    key = models.CharField(_("document"), max_length=40, choices=KEY_CHOICES)
    prefix = models.CharField(_("prefix"), max_length=12, blank=True)
    suffix = models.CharField(_("suffix"), max_length=12, blank=True)
    padding = models.PositiveSmallIntegerField(
        _("digits"), default=6, validators=[MinValueValidator(1), MaxValueValidator(12)]
    )
    next_number = models.PositiveIntegerField(_("next number"), default=1)
    include_year = models.BooleanField(_("include the year"), default=False)
    include_branch_code = models.BooleanField(_("include the branch code"), default=False)
    separator = models.CharField(_("separator"), max_length=3, default="-")
    reset_cycle = models.CharField(
        _("restart numbering"), max_length=8, choices=ResetCycle.choices, default=ResetCycle.NEVER
    )
    last_reset_on = models.DateField(_("last restarted"), null=True, blank=True)

    class Meta:
        ordering = ["key", "branch__name"]
        verbose_name = _("document series")
        verbose_name_plural = _("document series")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "branch", "key"], name="uniq_series_per_branch_key"),
        ]

    def __str__(self):
        where = self.branch.name if self.branch_id else _("all branches")
        return f"{self.get_key_display()} -- {where}"

    # ------------------------------------------------------------------ numbering

    def _due_for_reset(self, today):
        if self.reset_cycle == ResetCycle.NEVER:
            return False
        if self.last_reset_on is None:
            return True
        if self.reset_cycle == ResetCycle.YEARLY:
            return self.last_reset_on.year != today.year
        return (self.last_reset_on.year, self.last_reset_on.month) != (today.year, today.month)

    def format(self, number, today=None):
        today = today or timezone.localdate()
        parts = []
        if self.prefix:
            parts.append(self.prefix)
        if self.include_branch_code and self.branch_id:
            parts.append(self.branch.code)
        if self.include_year:
            parts.append(f"{today:%Y}")
        parts.append(str(number).zfill(self.padding))
        if self.suffix:
            parts.append(self.suffix)
        return (self.separator or "").join(parts)

    def peek(self, today=None):
        """What the next number would look like, without taking it."""
        today = today or timezone.localdate()
        number = 1 if self._due_for_reset(today) else self.next_number
        return self.format(number, today=today)

    @classmethod
    @transaction.atomic
    def take(cls, key, tenant, branch=None, today=None):
        """Hand out the next number for `key`, locking the row while doing it.

        The lock is the whole point: two receptionists registering a patient at the
        same moment must not be given the same MRN, and `next_number + 1` without one
        is exactly how that happens.
        """
        today = today or timezone.localdate()
        # Callers include provisioning and management commands, where no tenant is
        # active yet, so set one rather than reach past the scoped manager.
        with tenant_context(tenant):
            series = None
            if branch is not None:
                series = cls.objects.select_for_update(of=("self",)).filter(branch=branch, key=key).first()
            if series is None:
                series = (
                    cls.objects.select_for_update(of=("self",)).filter(branch__isnull=True, key=key).first()
                )
            if series is None:
                created = cls.objects.create(tenant=tenant, branch=None, key=key, **cls.DEFAULTS.get(key, {}))
                series = cls.objects.select_for_update(of=("self",)).get(pk=created.pk)
            return series._take(today)

    def _take(self, today):
        if self._due_for_reset(today):
            self.next_number = 1
            self.last_reset_on = today

        number = self.next_number
        self.next_number = number + 1
        self.save(update_fields=["next_number", "last_reset_on", "updated_at"])
        return self.format(number, today=today)


class DoseForm(models.TextChoices):
    """How the medicine arrives, which decides how a dose is even worded.

    A tablet is taken, drops are instilled, an injection is given. The prescription
    builder uses this to pick sensible defaults for route and frequency instead of
    asking a doctor the same four questions for every line.
    """

    TABLET = "tablet", _("Tablet")
    CAPSULE = "capsule", _("Capsule")
    SYRUP = "syrup", _("Syrup")
    SUSPENSION = "suspension", _("Suspension")
    INJECTION = "injection", _("Injection")
    INFUSION = "infusion", _("IV infusion")
    DROPS = "drops", _("Drops")
    INHALER = "inhaler", _("Inhaler")
    CREAM = "cream", _("Cream or ointment")
    SUPPOSITORY = "suppository", _("Suppository")
    SACHET = "sachet", _("Sachet")
    DEVICE = "device", _("Device or consumable")
    OTHER = "other", _("Other")


class MedicineQuerySet(TenantQuerySet):
    def active(self):
        return self.filter(is_active=True)

    def scanned(self, code):
        """The medicine a scanned label or pack names: its barcode, its code, or MED000123."""
        code = (code or "").strip()
        if not code:
            return None
        found = self.filter(models.Q(barcode=code) | models.Q(code=code)).first()
        prefix = Medicine.SCAN_PREFIX
        if found is None and code.upper().startswith(prefix) and code[len(prefix) :].isdigit():
            found = self.filter(pk=int(code[len(prefix) :])).first()
        return found

    def prescribable(self):
        return self.active().filter(is_discontinued=False)


class Medicine(TenantOwnedModel):
    """The medicine list a prescription draws from.

    Defined here, with the other master lists, rather than waiting for Phase 15's
    pharmacy. A prescription has to name something from the day consultations exist,
    and a hospital must not end up with two medicine lists -- one the doctors
    prescribe from and one the pharmacy dispenses from -- that drift apart. Phase 15
    hangs stock, batches, expiry and reorder levels off this row; it does not
    replace it.

    `generic_name` is the field that matters clinically and `brand_name` is what gets
    typed, so both are searched and both are shown.
    """

    brand_name = models.CharField(_("brand name"), max_length=120)
    generic_name = models.CharField(_("generic name"), max_length=160)
    strength = models.CharField(
        _("strength"), max_length=60, blank=True, help_text=_("e.g. 500 mg, 125 mg/5 ml")
    )
    dose_form = models.CharField(_("form"), max_length=20, choices=DoseForm.choices, default=DoseForm.TABLET)
    category = models.ForeignKey(
        MedicineCategory,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="medicines",
    )
    manufacturer = models.CharField(_("manufacturer"), max_length=120, blank=True)
    code = models.CharField(_("code"), max_length=30, blank=True)
    barcode = models.CharField(
        _("barcode"), max_length=40, blank=True, help_text=_("Scan the pack into this box.")
    )
    units_per_pack = models.PositiveIntegerField(
        _("units in a pack"),
        default=1,
        validators=[MinValueValidator(1)],
        help_text=_("Tablets in the box the supplier sells. Stock is counted in single units."),
    )

    #: Sold by the piece, the strip or the box: a strip holds `strip_size`, a box
    #: `units_per_pack`. Stock is always counted in pieces.
    strip_size = models.PositiveSmallIntegerField(
        _("pieces in a strip"),
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text=_("Leave empty if it is not sold by the strip."),
    )
    mrp = models.DecimalField(
        _("usual price of one"),
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=_("Filled in on a new delivery. Each batch keeps its own price."),
    )
    #: The DGDA register entry it was adopted from, if it was.
    catalog_ref = models.ForeignKey(
        "catalog.CatalogMedicine",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("catalogue entry"),
    )

    #: Flagged, not hidden. A doctor who prescribes one of these should be told why,
    #: and the warning has to reach the dispensing counter as well.
    is_controlled = models.BooleanField(
        _("controlled drug"),
        default=False,
        help_text=_("Needs a register entry when dispensed."),
    )
    is_high_alert = models.BooleanField(
        _("high alert"),
        default=False,
        help_text=_("Insulin, anticoagulants, concentrated electrolytes and the like."),
    )
    #: Discontinued, not deleted: yesterday's prescriptions still name it.
    is_discontinued = models.BooleanField(_("no longer stocked"), default=False)

    default_dose = models.CharField(_("usual dose"), max_length=60, blank=True)
    default_frequency = models.CharField(_("usual frequency"), max_length=40, blank=True)
    default_duration = models.CharField(_("usual duration"), max_length=40, blank=True)
    default_instructions = models.CharField(_("usual instruction"), max_length=160, blank=True)

    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(MedicineQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["brand_name"]
        verbose_name = _("medicine")
        verbose_name_plural = _("medicines")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "code"],
                condition=models.Q(code__gt=""),
                name="uniq_medicine_code_per_tenant",
            ),
            models.UniqueConstraint(
                fields=["tenant", "barcode"],
                condition=models.Q(barcode__gt=""),
                name="uniq_medicine_barcode_per_tenant",
            ),
            models.UniqueConstraint(
                fields=["tenant", "brand_name", "strength", "dose_form"],
                name="uniq_medicine_brand_strength_form_per_tenant",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "generic_name"]),
        ]

    def __str__(self):
        return self.label

    @property
    def label(self):
        """What a doctor recognises: brand, strength, form."""
        bits = [self.brand_name]
        if self.strength:
            bits.append(self.strength)
        return " ".join(bits)

    @property
    def full_label(self):
        return f"{self.label} ({self.generic_name})" if self.generic_name else self.label

    #: What a label prints when the pack has no barcode of its own and nobody gave a code.
    SCAN_PREFIX = "MED"

    @property
    def scan_code(self):
        """What its barcode label says, and what the counter's scanner reads back."""
        return self.barcode or self.code or f"{self.SCAN_PREFIX}{self.pk:06d}"

    @property
    def warnings(self):
        flags = []
        if self.is_controlled:
            flags.append(_("controlled"))
        if self.is_high_alert:
            flags.append(_("high alert"))
        if self.is_discontinued:
            flags.append(_("no longer stocked"))
        return flags
