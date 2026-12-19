"""Phase 11 -- the laboratory.

Four decisions worth stating.

**A test is a container of parameters, not a single value.** A "CBC" is not one
result, it is fifteen. Modelling a test as one row with one value would make a full
blood count fifteen tests and lose the fact that they share a sample, a price and a
report. So `LabTest` holds `LabParameter` rows, and a result is one row per
parameter.

**A reference range belongs to a parameter *and to who the patient is*.** Haemoglobin
normal for a man is anaemic for nobody and normal for a woman is lower; a newborn's
is higher than either. One pair of numbers per parameter would flag half the
hospital's women as anaemic and miss sick babies. So ranges carry sex and an age
window, and the narrowest matching range wins.

**Verification is a separate act from entry, by a different person.** A technician
enters, a pathologist verifies, and only then is the result released to the patient
and the ordering doctor. A result that appeared on a doctor's screen before anyone
checked it is the single most dangerous thing a lab system can do.

**A released result is never edited.** It is amended, with the reason recorded and
the previous value kept. Somebody may have acted on the first number.
"""

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import (
    TenantManager,
    TenantOwnedModel,
    TenantQuerySet,
)


class ActiveQuerySet(TenantQuerySet):
    def active(self):
        return self.filter(is_active=True)


# ------------------------------------------------------------- the catalogue


class Specimen(models.TextChoices):
    BLOOD = "blood", _("Blood")
    SERUM = "serum", _("Serum")
    PLASMA = "plasma", _("Plasma")
    URINE = "urine", _("Urine")
    STOOL = "stool", _("Stool")
    SPUTUM = "sputum", _("Sputum")
    SWAB = "swab", _("Swab")
    CSF = "csf", _("Cerebrospinal fluid")
    FLUID = "fluid", _("Body fluid")
    TISSUE = "tissue", _("Tissue")
    OTHER = "other", _("Other")


class LabSection(TenantOwnedModel):
    """Haematology, biochemistry, microbiology. The bench a sample goes to."""

    name = models.CharField(_("name"), max_length=80)
    code = models.CharField(_("code"), max_length=15)
    position = models.PositiveSmallIntegerField(
        _("order on the report"),
        default=0,
        help_text=_("Reports print sections in this order."),
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["position", "name"]
        verbose_name = _("lab section")
        verbose_name_plural = _("lab sections")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_labsection_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class LabTestQuerySet(TenantQuerySet):
    def active(self):
        return self.filter(is_active=True)

    def orderable(self):
        return self.active()


class LabTest(TenantOwnedModel):
    """One orderable test. Priced through Phase 6's service catalogue, not here."""

    name = models.CharField(_("name"), max_length=140)
    code = models.CharField(_("code"), max_length=25)
    short_name = models.CharField(_("short name"), max_length=40, blank=True)
    section = models.ForeignKey(
        LabSection, on_delete=models.PROTECT, related_name="tests", null=True, blank=True
    )
    #: One home for a price, as Phase 6 settled. The lab does not keep its own.
    service = models.ForeignKey(
        "masters.Service",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="lab_tests",
        help_text=_("What this is billed as. Prices live in the service catalogue."),
    )
    specimen = models.CharField(
        _("specimen"), max_length=15, choices=Specimen.choices, default=Specimen.BLOOD
    )
    container = models.CharField(
        _("container"), max_length=60, blank=True, help_text=_("e.g. EDTA, plain, fluoride.")
    )
    method = models.CharField(_("method"), max_length=120, blank=True)
    #: How long the lab promises. Used for the TAT report, and for a due time on the
    #: worklist so a sample that is running late is visible rather than forgotten.
    turnaround_hours = models.PositiveSmallIntegerField(
        _("turnaround (hours)"),
        default=24,
        help_text=_("How long from collection to a released result."),
    )
    preparation = models.CharField(
        _("patient preparation"),
        max_length=200,
        blank=True,
        help_text=_("Shown when the test is ordered: fasting, timing, and so on."),
    )
    is_outsourced = models.BooleanField(_("sent out"), default=False)
    outsourced_to = models.CharField(_("sent to"), max_length=120, blank=True)
    report_note = models.TextField(_("standing note on the report"), blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(LabTestQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("lab test")
        verbose_name_plural = _("lab tests")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_labtest_code_per_tenant"),
        ]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("lab:test_detail", kwargs={"pk": self.pk})

    @property
    def is_panel(self):
        return self.parameters.count() > 1

    def clean(self):
        if self.is_outsourced and not self.outsourced_to.strip():
            raise ValidationError({"outsourced_to": _("Say which lab it goes to.")})


class ResultKind(models.TextChoices):
    NUMERIC = "numeric", _("A number")
    TEXT = "text", _("Free text")
    CHOICE = "choice", _("One of a list")
    POSITIVE_NEGATIVE = "posneg", _("Positive or negative")


class LabParameter(TenantOwnedModel):
    """One measurable thing inside a test: haemoglobin, within a CBC."""

    test = models.ForeignKey(LabTest, on_delete=models.CASCADE, related_name="parameters")
    name = models.CharField(_("name"), max_length=120)
    code = models.CharField(_("code"), max_length=25, blank=True)
    unit = models.CharField(_("unit"), max_length=30, blank=True)
    kind = models.CharField(
        _("kind of result"), max_length=10, choices=ResultKind.choices, default=ResultKind.NUMERIC
    )
    choices_csv = models.CharField(
        _("allowed values"),
        max_length=250,
        blank=True,
        help_text=_("Comma separated, for a list result."),
    )
    decimals = models.PositiveSmallIntegerField(_("decimal places"), default=1)
    position = models.PositiveSmallIntegerField(_("order"), default=0)
    #: A heading row on the report with no value of its own ("Differential count:").
    is_heading = models.BooleanField(_("heading only"), default=False)
    formula = models.CharField(
        _("worked out from"),
        max_length=200,
        blank=True,
        help_text=_("Other parameter codes, e.g. (hdl/total)*100. Left blank it is typed in."),
    )
    note = models.CharField(_("note"), max_length=200, blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["position", "pk"]
        verbose_name = _("parameter")
        verbose_name_plural = _("parameters")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "test", "name"], name="uniq_labparameter_name_per_test"
            ),
        ]

    def __str__(self):
        return f"{self.name}{f' ({self.unit})' if self.unit else ''}"

    @property
    def choice_list(self):
        return [c.strip() for c in self.choices_csv.split(",") if c.strip()]

    def range_for(self, *, sex=None, age_years=None):
        """The narrowest reference range that fits this patient, or None.

        "Narrowest" because ranges overlap by design: a parameter usually has a
        catch-all pair and then tighter ones for women, for children, for newborns.
        A range naming a sex beats one that does not; among those, the one with the
        smallest age window wins. Picking the first match instead would mean the
        order rows happened to be entered in decided a patient's result.
        """
        candidates = []
        for reference in self.ranges.all():
            if not reference.is_active:
                continue
            if reference.sex and sex and reference.sex != sex:
                continue
            if reference.sex and not sex:
                continue
            if age_years is not None:
                if reference.min_age_years is not None and age_years < reference.min_age_years:
                    continue
                if reference.max_age_years is not None and age_years > reference.max_age_years:
                    continue
            elif reference.min_age_years is not None or reference.max_age_years is not None:
                continue
            candidates.append(reference)
        if not candidates:
            return None
        return sorted(candidates, key=lambda r: (0 if r.sex else 1, r.age_span))[0]


class LabReferenceRange(TenantOwnedModel):
    """Normal for whom. See `LabParameter.range_for`."""

    class Sex(models.TextChoices):
        MALE = "male", _("Male")
        FEMALE = "female", _("Female")

    parameter = models.ForeignKey(LabParameter, on_delete=models.CASCADE, related_name="ranges")
    sex = models.CharField(_("sex"), max_length=10, choices=Sex.choices, blank=True)
    min_age_years = models.PositiveSmallIntegerField(_("from age"), null=True, blank=True)
    max_age_years = models.PositiveSmallIntegerField(_("to age"), null=True, blank=True)
    low = models.DecimalField(_("low"), max_digits=12, decimal_places=4, null=True, blank=True)
    high = models.DecimalField(_("high"), max_digits=12, decimal_places=4, null=True, blank=True)
    #: Beyond this, somebody is telephoned. Not a styling flag.
    critical_low = models.DecimalField(
        _("critical low"), max_digits=12, decimal_places=4, null=True, blank=True
    )
    critical_high = models.DecimalField(
        _("critical high"), max_digits=12, decimal_places=4, null=True, blank=True
    )
    text_normal = models.CharField(
        _("normal value"),
        max_length=120,
        blank=True,
        help_text=_("For a result that is not a number, e.g. “Negative”."),
    )
    display = models.CharField(
        _("printed as"),
        max_length=120,
        blank=True,
        help_text=_("Overrides the printed range, e.g. “< 200”."),
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["parameter", "sex", "min_age_years"]
        verbose_name = _("reference range")
        verbose_name_plural = _("reference ranges")

    def __str__(self):
        return f"{self.parameter}: {self.printed}"

    def clean(self):
        if self.low is not None and self.high is not None and self.high < self.low:
            raise ValidationError({"high": _("The upper figure is below the lower one.")})
        if (
            self.min_age_years is not None
            and self.max_age_years is not None
            and self.max_age_years < self.min_age_years
        ):
            raise ValidationError({"max_age_years": _("The upper age is below the lower one.")})

    @property
    def age_span(self):
        """How wide this range's age window is; used to pick the narrowest."""
        low = self.min_age_years if self.min_age_years is not None else 0
        high = self.max_age_years if self.max_age_years is not None else 200
        return high - low

    @property
    def printed(self):
        if self.display:
            return self.display
        if self.low is not None and self.high is not None:
            return f"{_trim(self.low)} - {_trim(self.high)}"
        if self.low is not None:
            return f"> {_trim(self.low)}"
        if self.high is not None:
            return f"< {_trim(self.high)}"
        return self.text_normal

    @property
    def critical_printed(self):
        bits = []
        if self.critical_low is not None:
            bits.append(f"< {_trim(self.critical_low)}")
        if self.critical_high is not None:
            bits.append(f"> {_trim(self.critical_high)}")
        return ", ".join(bits)

    def flag_for(self, value):
        """H, L, HH, LL or "" for a numeric value. The whole point of the range."""
        if value is None:
            return ""
        if self.critical_low is not None and value < self.critical_low:
            return "LL"
        if self.critical_high is not None and value > self.critical_high:
            return "HH"
        if self.low is not None and value < self.low:
            return "L"
        if self.high is not None and value > self.high:
            return "H"
        return ""


def _trim(value):
    """Print 4.0 as 4 and 4.50 as 4.5. A reference range full of zeros reads badly."""
    text = f"{Decimal(value):f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


class LabPackage(TenantOwnedModel):
    """A bundle sold as one: "executive health check". Priced as its own service."""

    name = models.CharField(_("name"), max_length=140)
    code = models.CharField(_("code"), max_length=25)
    tests = models.ManyToManyField(LabTest, related_name="packages", blank=True)
    service = models.ForeignKey(
        "masters.Service", on_delete=models.PROTECT, null=True, blank=True, related_name="lab_packages"
    )
    description = models.TextField(_("description"), blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("lab package")
        verbose_name_plural = _("lab packages")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_labpackage_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


# ---------------------------------------------------------------- the order


class OrderStatus(models.TextChoices):
    ORDERED = "ordered", _("Ordered")
    COLLECTED = "collected", _("Sample collected")
    IN_PROCESS = "in_process", _("In process")
    ENTERED = "entered", _("Result entered")
    VERIFIED = "verified", _("Verified")
    RELEASED = "released", _("Released")
    CANCELLED = "cancelled", _("Cancelled")


#: Statuses a patient or doctor may see a result in. Anything earlier is the lab's
#: own business, and showing it would mean showing unverified numbers.
VISIBLE_STATUSES = (OrderStatus.RELEASED,)

OPEN_STATUSES = (
    OrderStatus.ORDERED,
    OrderStatus.COLLECTED,
    OrderStatus.IN_PROCESS,
    OrderStatus.ENTERED,
    OrderStatus.VERIFIED,
)


class Urgency(models.TextChoices):
    ROUTINE = "routine", _("Routine")
    URGENT = "urgent", _("Urgent")
    STAT = "stat", _("At once")


class LabOrderQuerySet(TenantQuerySet):
    def open(self):
        return self.filter(status__in=OPEN_STATUSES)

    def released(self):
        return self.filter(status=OrderStatus.RELEASED)

    def awaiting_collection(self):
        return self.filter(status=OrderStatus.ORDERED)

    def awaiting_verification(self):
        return self.filter(status=OrderStatus.ENTERED)

    def overdue(self):
        """Open past the promised turnaround. The point of promising one."""
        return self.open().filter(due_at__lt=timezone.now())


class LabOrder(TenantOwnedModel):
    """One request: this patient, these tests, this day."""

    number = models.CharField(_("number"), max_length=30, blank=True)
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="lab_orders")
    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="lab_orders")
    doctor = models.ForeignKey(
        "staff.Doctor",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_orders",
        help_text=_("Blank for a walk-in who brought no prescription."),
    )
    referred_by = models.CharField(
        _("referred by"),
        max_length=160,
        blank=True,
        help_text=_("An outside doctor, when they are not on our list."),
    )
    consultation = models.ForeignKey(
        "emr.Consultation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_orders",
    )
    urgency = models.CharField(_("urgency"), max_length=10, choices=Urgency.choices, default=Urgency.ROUTINE)
    status = models.CharField(
        _("status"), max_length=12, choices=OrderStatus.choices, default=OrderStatus.ORDERED
    )
    clinical_note = models.TextField(
        _("clinical note"),
        blank=True,
        help_text=_("Why the test was asked for. A pathologist reads this."),
    )

    ordered_at = models.DateTimeField(_("ordered"), default=timezone.now)
    ordered_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: Collection, not ordering, starts the clock: a sample taken four hours late is
    #: not the lab's delay, and a turnaround measured from ordering would say it was.
    collected_at = models.DateTimeField(_("sample collected"), null=True, blank=True)
    collected_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    due_at = models.DateTimeField(_("due"), null=True, blank=True)
    released_at = models.DateTimeField(_("released"), null=True, blank=True)
    released_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    cancelled_reason = models.CharField(_("why it was cancelled"), max_length=200, blank=True)

    #: What a QR on the printed report points at, so a report can be checked without
    #: anybody signing in. Random, not derived from the order id.
    verify_token = models.CharField(_("verification token"), max_length=32, blank=True, db_index=True)

    objects = TenantManager.from_queryset(LabOrderQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-ordered_at"]
        verbose_name = _("lab order")
        verbose_name_plural = _("lab orders")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "number"],
                condition=models.Q(number__gt=""),
                name="uniq_laborder_number_per_tenant",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "status", "-ordered_at"]),
            models.Index(fields=["tenant", "patient", "-ordered_at"]),
        ]
        # Verifying and releasing are their own permissions, not "change". A
        # technician entering results must not be able to sign them off as a
        # pathologist, which is the entire point of the two-step.
        permissions = [
            ("verify_laborder", "Can verify lab results"),
            ("release_laborder", "Can release a lab report"),
        ]

    def __str__(self):
        return self.number or f"Lab {self.pk}"

    def get_absolute_url(self):
        return reverse("lab:order_detail", kwargs={"pk": self.pk})

    @property
    def is_open(self):
        return self.status in OPEN_STATUSES

    @property
    def is_released(self):
        return self.status == OrderStatus.RELEASED

    @property
    def is_overdue(self):
        return bool(self.is_open and self.due_at and self.due_at < timezone.now())

    @property
    def status_class(self):
        return {
            OrderStatus.ORDERED: "badge-muted",
            OrderStatus.COLLECTED: "badge-info",
            OrderStatus.IN_PROCESS: "badge-info",
            OrderStatus.ENTERED: "badge-warning",
            OrderStatus.VERIFIED: "badge-warning",
            OrderStatus.RELEASED: "badge-success",
            OrderStatus.CANCELLED: "badge-danger",
        }.get(self.status, "badge-muted")

    @property
    def turnaround_hours(self):
        """Collection to release, in hours, or None while it is still running."""
        if not self.collected_at or not self.released_at:
            return None
        return round((self.released_at - self.collected_at).total_seconds() / 3600, 1)

    @property
    def has_critical(self):
        return any(r.flag in ("HH", "LL") for r in self.results.all())

    @property
    def patient_age_years(self):
        """The patient's age *at the time of the order*, for reference ranges.

        Their age today would be wrong on an old report, and a reference range is
        only meaningful against the age the patient was when the sample was taken.
        """
        dob = self.patient.date_of_birth
        if not dob:
            return None
        on = timezone.localtime(self.ordered_at).date() if self.ordered_at else date.today()
        return on.year - dob.year - ((on.month, on.day) < (dob.month, dob.day))

    def compute_due_at(self):
        """Longest promised turnaround among the tests ordered, from collection."""
        start = self.collected_at or self.ordered_at or timezone.now()
        hours = max([item.test.turnaround_hours for item in self.items.select_related("test")] or [24])
        if self.urgency == Urgency.STAT:
            hours = min(hours, 2)
        elif self.urgency == Urgency.URGENT:
            hours = min(hours, 6)
        return start + timedelta(hours=hours)


class LabOrderItem(TenantOwnedModel):
    """One test on an order. Priced as it stood on the day, like everything else."""

    order = models.ForeignKey(LabOrder, on_delete=models.CASCADE, related_name="items")
    test = models.ForeignKey(LabTest, on_delete=models.PROTECT, related_name="order_items")
    package = models.ForeignKey(
        LabPackage, on_delete=models.SET_NULL, null=True, blank=True, related_name="order_items"
    )
    price = models.DecimalField(_("price"), max_digits=10, decimal_places=2, default=Decimal("0"))
    is_cancelled = models.BooleanField(_("cancelled"), default=False)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("ordered test")
        verbose_name_plural = _("ordered tests")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "order", "test"], name="uniq_labitem_test_per_order"),
        ]

    def __str__(self):
        return str(self.test)


class Sample(TenantOwnedModel):
    """A tube. Barcoded, because the label on the tube is the only thing in the
    whole chain that physically travels with the specimen."""

    order = models.ForeignKey(LabOrder, on_delete=models.CASCADE, related_name="samples")
    barcode = models.CharField(_("barcode"), max_length=40)
    specimen = models.CharField(_("specimen"), max_length=15, choices=Specimen.choices)
    container = models.CharField(_("container"), max_length=60, blank=True)
    collected_at = models.DateTimeField(_("collected"), default=timezone.now)
    collected_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    received_at = models.DateTimeField(_("received in the lab"), null=True, blank=True)
    is_rejected = models.BooleanField(_("rejected"), default=False)
    rejection_reason = models.CharField(
        _("why it was rejected"),
        max_length=200,
        blank=True,
        help_text=_("Haemolysed, clotted, too little, unlabelled."),
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-collected_at"]
        verbose_name = _("sample")
        verbose_name_plural = _("samples")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "barcode"], name="uniq_sample_barcode_per_tenant"),
        ]

    def __str__(self):
        return self.barcode

    def clean(self):
        if self.is_rejected and not self.rejection_reason.strip():
            raise ValidationError({"rejection_reason": _("Say why it was rejected.")})


class LabResult(TenantOwnedModel):
    """One parameter's value on one order.

    The reference range in force is **copied here** when the result is entered.
    A range the lab revises next year must not silently reinterpret a result already
    sitting in a patient's file: the flag on an old report has to keep meaning what
    it meant when a doctor read it.
    """

    order = models.ForeignKey(LabOrder, on_delete=models.CASCADE, related_name="results")
    test = models.ForeignKey(LabTest, on_delete=models.PROTECT, related_name="results")
    parameter = models.ForeignKey(LabParameter, on_delete=models.PROTECT, related_name="results")

    value_numeric = models.DecimalField(_("value"), max_digits=14, decimal_places=4, null=True, blank=True)
    value_text = models.CharField(_("value"), max_length=250, blank=True)
    flag = models.CharField(_("flag"), max_length=2, blank=True)

    #: Copied at entry. See the class docstring.
    unit = models.CharField(_("unit"), max_length=30, blank=True)
    range_printed = models.CharField(_("reference"), max_length=120, blank=True)
    range_low = models.DecimalField(_("range low"), max_digits=12, decimal_places=4, null=True, blank=True)
    range_high = models.DecimalField(_("range high"), max_digits=12, decimal_places=4, null=True, blank=True)

    note = models.CharField(_("note"), max_length=250, blank=True)
    entered_at = models.DateTimeField(_("entered"), null=True, blank=True)
    entered_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    verified_at = models.DateTimeField(_("verified"), null=True, blank=True)
    verified_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: Set when a released result is corrected. The old value stays in the history.
    amended_at = models.DateTimeField(_("amended"), null=True, blank=True)
    amendment_reason = models.CharField(_("why it was amended"), max_length=250, blank=True)
    previous_value = models.CharField(_("previous value"), max_length=250, blank=True)
    critical_told_to = models.CharField(
        _("critical value told to"),
        max_length=160,
        blank=True,
        help_text=_(
            "Who was telephoned, and when. A critical result that nobody was told about is a near miss."
        ),
    )
    critical_told_at = models.DateTimeField(_("told at"), null=True, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["test__name", "parameter__position", "pk"]
        verbose_name = _("result")
        verbose_name_plural = _("results")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "order", "parameter"], name="uniq_labresult_parameter_per_order"
            ),
        ]

    def __str__(self):
        return f"{self.parameter}: {self.display_value}"

    def set_value(self, raw):
        """Store what was typed. Returns whether that changed anything.

        "<0.01" keeps both halves: the number to judge it by, and the words to
        print, because a report saying 0.01 claims something the machine did not.
        """
        number, text = parse_number(raw)
        words = text if number is None or text[0] in "<>=~" else ""
        changed = self.value_numeric != number or self.value_text != words
        self.value_numeric, self.value_text = number, words
        return changed

    @property
    def entry_value(self):
        """For the input box: exactly what is stored. The printed form is rounded,
        and posting a rounded value back would quietly change the result."""
        if self.value_text or self.value_numeric is None:
            return self.value_text
        return f"{self.value_numeric.normalize():f}"

    @property
    def display_value(self):
        if self.value_text:
            return self.value_text
        if self.value_numeric is not None:
            # Printed to the precision the parameter declares, trailing zeros and
            # all. Stripping them puts "13" next to "11.5" in the same column of
            # the same report, which reads as two different instruments.
            places = self.parameter.decimals if self.parameter_id else 2
            return f"{self.value_numeric:.{places}f}"
        return self.value_text

    @property
    def has_value(self):
        return self.value_numeric is not None or bool(self.value_text.strip())

    @property
    def is_abnormal(self):
        return bool(self.flag)

    @property
    def is_critical(self):
        return self.flag in ("HH", "LL")

    @property
    def flag_class(self):
        return {
            "H": "result-high",
            "L": "result-low",
            "HH": "result-critical",
            "LL": "result-critical",
        }.get(self.flag, "")

    def recompute_flag(self):
        """Work out H/L/HH/LL from the range copied onto this row."""
        if self.value_numeric is None:
            self.flag = ""
            return self.flag
        value = self.value_numeric
        if self.range_low is not None and value < self.range_low:
            self.flag = "L"
        elif self.range_high is not None and value > self.range_high:
            self.flag = "H"
        else:
            self.flag = ""
        return self.flag


class LabResultHistory(TenantOwnedModel):
    """What a result said before it was amended.

    Kept because somebody may already have acted on the first number, and "the
    result was always 4.2" is not a thing a laboratory gets to say.
    """

    result = models.ForeignKey(LabResult, on_delete=models.CASCADE, related_name="history")
    value = models.CharField(_("value"), max_length=250)
    flag = models.CharField(_("flag"), max_length=2, blank=True)
    changed_at = models.DateTimeField(_("changed"), default=timezone.now)
    changed_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    reason = models.CharField(_("reason"), max_length=250, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-changed_at"]
        verbose_name = _("result history")
        verbose_name_plural = _("result history")

    def __str__(self):
        return f"{self.result_id}: {self.value}"


def parse_number(raw):
    """A result typed as "<0.01" or "12,5" should not be lost to a crash.

    Returns (decimal_or_None, cleaned_text). A value the lab cannot put a number to
    is still a result worth storing: it goes in the text column and simply carries
    no flag.
    """
    if raw is None:
        return None, ""
    text = str(raw).strip()
    if not text:
        return None, ""
    cleaned = text.replace(",", ".").lstrip("<>=~ ").strip()
    try:
        number = Decimal(cleaned)
        # Decimal reads "nan" and "inf" as numbers. The column cannot, and neither can a chart.
        return (number if number.is_finite() else None), text
    except (InvalidOperation, ValueError):
        return None, text
