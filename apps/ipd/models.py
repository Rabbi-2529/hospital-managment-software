"""Inpatients: who is in which bed, what is done for them, and how they leave.

Three ideas hold the rest up.

**A bed stay is history, not a field.** Where a patient slept on the fourteenth is a
question somebody asks -- the biller, an infection-control nurse, a court -- so each
move closes one `BedStay` and opens another, and nothing is overwritten.

**A bed's status follows from that.** `masters.Bed.status` is only ever written by
`apps.ipd.services`, in the same transaction as the stay it describes.

**Bedside entries are added, never edited.** A nurse's note, a dose given, 200 ml of
saline: a wrong one is struck out with a reason and stays readable. A chart that can
be quietly changed is not a record of anything.
"""

from datetime import datetime, time
from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core import uploads
from apps.core.crypto import EncryptedCharField
from apps.core.models import TenantManager, TenantOwnedModel, TenantQuerySet
from apps.core.storage import tenant_upload_to
from apps.emr.models import Route
from apps.masters.models import ActiveQuerySet

# ------------------------------------------------------------------ admission


class AdmissionSource(models.TextChoices):
    OPD = "opd", _("From the outpatient clinic")
    EMERGENCY = "emergency", _("From emergency")
    DIRECT = "direct", _("Direct admission")
    TRANSFER = "transfer", _("From another hospital")


class AdmissionStatus(models.TextChoices):
    ADMITTED = "admitted", _("Admitted")
    LEAVING = "leaving", _("Discharge ordered")
    DISCHARGED = "discharged", _("Discharged")
    CANCELLED = "cancelled", _("Cancelled")


#: The patient is in a bed. Both of these hold one.
IN_HOUSE = (AdmissionStatus.ADMITTED, AdmissionStatus.LEAVING)


class Outcome(models.TextChoices):
    RECOVERED = "recovered", _("Recovered")
    IMPROVED = "improved", _("Improved")
    UNCHANGED = "unchanged", _("Not improved")
    REFERRED = "referred", _("Referred elsewhere")
    LAMA = "lama", _("Left against medical advice")
    ABSCONDED = "absconded", _("Left without telling anybody")
    DIED = "died", _("Died")


class AdmissionQuerySet(TenantQuerySet):
    def in_house(self):
        return self.filter(status__in=IN_HOUSE)


class Admission(TenantOwnedModel):
    """One stay in hospital, from the desk to the gate."""

    number = models.CharField(_("number"), max_length=30, blank=True)
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="admissions")
    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="admissions")
    department = models.ForeignKey(
        "masters.Department",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="admissions",
    )
    consultant = models.ForeignKey(
        "staff.Doctor", on_delete=models.PROTECT, related_name="admissions", verbose_name=_("under")
    )
    source = models.CharField(
        _("how they came"), max_length=12, choices=AdmissionSource.choices, default=AdmissionSource.DIRECT
    )
    #: The note that decided it, when there was one.
    consultation = models.ForeignKey(
        "emr.Consultation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="admissions",
    )
    referred_by = models.CharField(_("referred by"), max_length=160, blank=True)
    reason = models.TextField(_("reason for admission"))
    provisional_diagnosis = models.CharField(_("provisional diagnosis"), max_length=250, blank=True)

    guardian_name = models.CharField(_("guardian or attendant"), max_length=150, blank=True)
    guardian_relation = models.CharField(_("relationship"), max_length=60, blank=True)
    guardian_phone = models.CharField(_("guardian's phone"), max_length=20, blank=True)

    admitted_at = models.DateTimeField(_("admitted"), default=timezone.now)
    admitted_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    expected_discharge_on = models.DateField(_("expected to leave on"), null=True, blank=True)
    status = models.CharField(
        _("status"), max_length=12, choices=AdmissionStatus.choices, default=AdmissionStatus.ADMITTED
    )
    cancelled_reason = models.CharField(_("why it was cancelled"), max_length=200, blank=True)

    # ---- leaving
    outcome = models.CharField(_("outcome"), max_length=12, choices=Outcome.choices, blank=True)
    discharge_note = models.CharField(_("discharge note"), max_length=250, blank=True)
    discharge_ordered_at = models.DateTimeField(_("discharge ordered"), null=True, blank=True)
    discharge_ordered_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    discharged_at = models.DateTimeField(_("left"), null=True, blank=True)
    discharged_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    # ---- the bill. The money itself -- deposits, payments, discounts -- is on the
    # `billing.Bill` made when this closes. What is here is the total of what the ward
    # posted, and whether accounts let them go.
    bill_number = models.CharField(_("bill number"), max_length=30, blank=True)
    bill_total = models.DecimalField(_("bill total"), max_digits=12, decimal_places=2, null=True, blank=True)
    bill_finalised_at = models.DateTimeField(_("bill closed"), null=True, blank=True)
    bill_finalised_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    bill_cleared_at = models.DateTimeField(_("bill cleared"), null=True, blank=True)
    bill_cleared_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    bill_note = models.CharField(
        _("how it was settled"), max_length=200, blank=True, help_text=_("Receipt number, or who is paying.")
    )
    gate_pass_number = models.CharField(_("gate pass"), max_length=30, blank=True)

    objects = TenantManager.from_queryset(AdmissionQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-admitted_at"]
        verbose_name = _("admission")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "number"],
                condition=Q(number__gt=""),
                name="uniq_admission_number_per_tenant",
            ),
            # One patient, one bed. Checked in the service for the message, and here
            # because two receptionists can pass that check in the same second.
            models.UniqueConstraint(
                fields=["tenant", "patient"],
                condition=Q(status__in=("admitted", "leaving")),
                name="uniq_open_admission_per_patient",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "status", "-admitted_at"]),
            models.Index(fields=["tenant", "patient", "-admitted_at"]),
        ]
        permissions = [
            # Four acts by four people, and the reason they are not just "change".
            ("discharge_admission", "Can order a discharge"),
            ("finalise_admission", "Can close and reopen an inpatient bill"),
            ("clear_admission", "Can clear an inpatient bill"),
            ("release_admission", "Can issue a gate pass"),
        ]

    def __str__(self):
        return self.number or f"Admission {self.pk}"

    def get_absolute_url(self):
        return reverse("ipd:detail", kwargs={"pk": self.pk})

    @property
    def is_in_house(self):
        return self.status in IN_HOUSE

    @property
    def is_bill_closed(self):
        return self.bill_finalised_at is not None

    @property
    def current_stay(self):
        """Where they are, or None. Uses what is prefetched rather than asking again."""
        return next((stay for stay in self.stays.all() if stay.ended_at is None), None)

    @property
    def last_bed(self):
        stays = list(self.stays.all())
        return stays[-1].bed if stays else None

    @property
    def length_of_stay(self):
        """Nights so far, counted the way the bill counts them: at least one."""
        end = timezone.localtime(self.discharged_at or timezone.now()).date()
        return max((end - timezone.localtime(self.admitted_at).date()).days, 1)

    @property
    def day_number(self):
        """What the ward calls today: the day they came is day 1."""
        return (timezone.localdate() - timezone.localtime(self.admitted_at).date()).days + 1

    @property
    def status_class(self):
        return {
            AdmissionStatus.ADMITTED: "badge-info",
            AdmissionStatus.LEAVING: "badge-warning",
            AdmissionStatus.DISCHARGED: "badge-success",
            AdmissionStatus.CANCELLED: "badge-danger",
        }.get(self.status, "badge-muted")


class BedStay(TenantOwnedModel):
    """One patient in one bed, from when to when."""

    admission = models.ForeignKey(Admission, on_delete=models.CASCADE, related_name="stays")
    bed = models.ForeignKey("masters.Bed", on_delete=models.PROTECT, related_name="stays")
    started_at = models.DateTimeField(_("from"), default=timezone.now)
    ended_at = models.DateTimeField(_("until"), null=True, blank=True)
    reason = models.CharField(_("why they moved"), max_length=200, blank=True)
    moved_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["started_at", "pk"]
        verbose_name = _("bed stay")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "bed"], condition=Q(ended_at__isnull=True), name="uniq_open_stay_per_bed"
            ),
            models.UniqueConstraint(
                fields=["tenant", "admission"],
                condition=Q(ended_at__isnull=True),
                name="uniq_open_stay_per_admission",
            ),
        ]
        # Not `masters.change_bed`: whoever changes the sheets says when a bed is
        # ready, and should not thereby be able to renumber it or change its price.
        permissions = [("manage_bedstay", "Can mark beds clean, held or out of service")]

    def __str__(self):
        return f"{self.admission} in {self.bed}"


class BedReservation(TenantOwnedModel):
    """A bed held for somebody who is on their way."""

    bed = models.ForeignKey("masters.Bed", on_delete=models.CASCADE, related_name="reservations")
    patient = models.ForeignKey(
        "patients.Patient", on_delete=models.CASCADE, null=True, blank=True, related_name="bed_reservations"
    )
    held_for = models.CharField(
        _("held for"), max_length=160, help_text=_("A name, when they are not registered yet.")
    )
    until = models.DateTimeField(_("until"))
    reserved_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    ended_at = models.DateTimeField(_("ended"), null=True, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("bed reservation")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "bed"],
                condition=Q(ended_at__isnull=True),
                name="uniq_open_reservation_per_bed",
            ),
        ]

    def __str__(self):
        return f"{self.bed} for {self.held_for}"

    @property
    def has_lapsed(self):
        return self.until < timezone.now()


# --------------------------------------------------------------------- charges


class ChargeKind(models.TextChoices):
    BED = "bed", _("Bed")
    NURSING = "nursing", _("Nursing")
    VISIT = "visit", _("Doctor's visit")
    LAB = "lab", _("Laboratory")
    IMAGING = "imaging", _("Imaging")
    THEATRE = "theatre", _("Operation")
    PHARMACY = "pharmacy", _("Medicines")
    BLOOD = "blood", _("Blood")
    AMBULANCE = "ambulance", _("Ambulance")
    SERVICE = "service", _("Service")


class ChargeQuerySet(TenantQuerySet):
    def standing(self):
        """What is actually owed: posted and not struck out."""
        return self.filter(voided_at__isnull=True)


class IpdCharge(TenantOwnedModel):
    """One line on an inpatient bill, posted on the day it was earned.

    `source_key` says what the line is *for* -- the bed on 3 March, lab line 812 -- and
    is unique within the admission. That is what lets the nightly job, the person
    opening the bill and the person closing it all post the same day without anybody
    being charged twice. A struck-out line keeps its key, so the next run does not
    politely put it back.
    """

    admission = models.ForeignKey(Admission, on_delete=models.CASCADE, related_name="charges")
    kind = models.CharField(_("kind"), max_length=10, choices=ChargeKind.choices)
    service = models.ForeignKey(
        "masters.Service", on_delete=models.PROTECT, null=True, blank=True, related_name="ipd_charges"
    )
    #: Who did it and who asked for it, for the commission each is owed.
    doctor = models.ForeignKey(
        "staff.Doctor", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    referrer = models.ForeignKey(
        "staff.Doctor", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    description = models.CharField(_("description"), max_length=200)
    charged_on = models.DateField(_("date"), default=timezone.localdate)
    quantity = models.PositiveSmallIntegerField(
        _("quantity"), default=1, validators=[MinValueValidator(1), MaxValueValidator(999)]
    )
    unit_price = models.DecimalField(_("price"), max_digits=12, decimal_places=2)
    amount = models.DecimalField(_("amount"), max_digits=12, decimal_places=2)
    source_key = models.CharField(_("source"), max_length=60, blank=True, editable=False)
    posted_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    voided_at = models.DateTimeField(_("struck out"), null=True, blank=True)
    voided_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    void_reason = models.CharField(_("why it was struck out"), max_length=200, blank=True)

    objects = TenantManager.from_queryset(ChargeQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["charged_on", "pk"]
        verbose_name = _("inpatient charge")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "admission", "source_key"],
                condition=Q(source_key__gt=""),
                name="uniq_ipdcharge_source",
            ),
        ]

    def __str__(self):
        return f"{self.description}: {self.amount}"

    def save(self, *args, **kwargs):
        self.amount = (Decimal(self.unit_price) * self.quantity).quantize(Decimal("0.01"))
        super().save(*args, **kwargs)


# ------------------------------------------------------------------ ward notes


class WardRound(TenantOwnedModel):
    """A doctor came to the bed. Both a clinical entry and the reason for a visit fee."""

    admission = models.ForeignKey(Admission, on_delete=models.CASCADE, related_name="rounds")
    doctor = models.ForeignKey("staff.Doctor", on_delete=models.PROTECT, related_name="ward_rounds")
    seen_at = models.DateTimeField(_("seen at"), default=timezone.now)
    note = models.TextField(_("progress note"))
    plan = models.TextField(_("plan"), blank=True)
    is_chargeable = models.BooleanField(
        _("charge the visit fee"),
        default=True,
        help_text=_("One fee a day for each doctor, however many times they come."),
    )
    written_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-seen_at", "-pk"]
        verbose_name = _("ward round")

    def __str__(self):
        return f"{self.doctor} at {timezone.localtime(self.seen_at):%d %b %H:%M}"


class NursingShift(models.TextChoices):
    MORNING = "morning", _("Morning")
    EVENING = "evening", _("Evening")
    NIGHT = "night", _("Night")


class NursingNote(TenantOwnedModel):
    admission = models.ForeignKey(Admission, on_delete=models.CASCADE, related_name="nursing_notes")
    written_at = models.DateTimeField(_("written"), default=timezone.now)
    shift = models.CharField(_("shift"), max_length=10, choices=NursingShift.choices)
    note = models.TextField(_("note"))
    is_handover = models.BooleanField(
        _("for the next shift"), default=False, help_text=_("Shown first to whoever comes on next.")
    )
    written_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-written_at", "-pk"]
        verbose_name = _("nursing note")

    def __str__(self):
        return self.note[:60]


class StrikeableQuerySet(TenantQuerySet):
    def standing(self):
        return self.filter(struck_at__isnull=True)


class StrikeableEntry(TenantOwnedModel):
    """A bedside entry that can be struck out with a reason, and never removed."""

    struck_at = models.DateTimeField(_("struck out"), null=True, blank=True)
    struck_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    strike_reason = models.CharField(_("why it was struck out"), max_length=200, blank=True)

    class Meta:
        abstract = True


class FluidDirection(models.TextChoices):
    IN = "in", _("In")
    OUT = "out", _("Out")


class FluidKind(models.TextChoices):
    ORAL = "oral", _("By mouth")
    IV = "iv", _("IV fluid")
    BLOOD = "blood", _("Blood")
    TUBE = "tube", _("Tube feed")
    URINE = "urine", _("Urine")
    VOMIT = "vomit", _("Vomit")
    DRAIN = "drain", _("Drain")
    STOOL = "stool", _("Stool")
    ASPIRATE = "aspirate", _("Aspirate")


#: Which way each kind goes. Asking a tired nurse to pick both would, sooner or later,
#: record 600 ml of urine going in.
FLUIDS_IN = (FluidKind.ORAL, FluidKind.IV, FluidKind.BLOOD, FluidKind.TUBE)


class FluidEntry(StrikeableEntry):
    admission = models.ForeignKey(Admission, on_delete=models.CASCADE, related_name="fluids")
    recorded_at = models.DateTimeField(_("at"), default=timezone.now)
    kind = models.CharField(_("what"), max_length=10, choices=FluidKind.choices)
    direction = models.CharField(_("in or out"), max_length=3, choices=FluidDirection.choices, editable=False)
    millilitres = models.PositiveIntegerField(
        _("ml"), validators=[MinValueValidator(1), MaxValueValidator(5000)]
    )
    note = models.CharField(_("note"), max_length=160, blank=True)
    recorded_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    objects = TenantManager.from_queryset(StrikeableQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-recorded_at", "-pk"]
        verbose_name = _("fluid entry")
        verbose_name_plural = _("fluid entries")

    def __str__(self):
        return f"{self.get_kind_display()} {self.millilitres} ml"

    def save(self, *args, **kwargs):
        self.direction = FluidDirection.IN if self.kind in FLUIDS_IN else FluidDirection.OUT
        super().save(*args, **kwargs)


# ------------------------------------------------------------------- medicines


class DoseKind(models.TextChoices):
    REGULAR = "regular", _("Regular")
    PRN = "prn", _("When needed")
    STAT = "stat", _("Once, now")


#: When each usual frequency is given on a ward. A starting point the doctor can change,
#: so that "1+0+1" means the same two rounds to everybody reading the chart.
USUAL_TIMES = {
    "1+0+0": ["08:00"],
    "0+1+0": ["14:00"],
    "0+0+1": ["22:00"],
    "1+0+1": ["08:00", "20:00"],
    "1+1+1": ["08:00", "14:00", "22:00"],
    "1+1+1+1": ["06:00", "12:00", "18:00", "23:00"],
}


class MedicationOrderQuerySet(TenantQuerySet):
    def running(self):
        return self.filter(stopped_at__isnull=True)


class MedicationOrder(TenantOwnedModel):
    """What the doctor wants given. A change of dose is a stop and a new order."""

    admission = models.ForeignKey(Admission, on_delete=models.CASCADE, related_name="medication_orders")
    medicine = models.ForeignKey(
        "masters.Medicine", on_delete=models.PROTECT, null=True, blank=True, related_name="ward_orders"
    )
    written_as = models.CharField(_("medicine"), max_length=200)
    dose = models.CharField(_("dose"), max_length=60, help_text=_("e.g. 1 g, 2 tablets, 500 ml."))
    route = models.CharField(_("route"), max_length=15, choices=Route.choices, default=Route.ORAL)
    kind = models.CharField(_("given"), max_length=10, choices=DoseKind.choices, default=DoseKind.REGULAR)
    #: "HH:MM" strings, sorted. Empty for PRN and STAT.
    times = models.JSONField(_("times"), default=list, blank=True)
    max_per_day = models.PositiveSmallIntegerField(
        _("most in a day"),
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(24)],
        help_text=_("For when-needed medicines. The chart refuses the next one."),
    )
    instructions = models.CharField(_("instructions"), max_length=200, blank=True)
    doctor = models.ForeignKey("staff.Doctor", on_delete=models.PROTECT, related_name="ward_medicines")
    started_at = models.DateTimeField(_("from"), default=timezone.now)
    ends_on = models.DateField(_("last day"), null=True, blank=True)
    #: Filled when the order clashes with a recorded allergy and was written anyway.
    allergy_override = models.CharField(_("why, despite the allergy"), max_length=200, blank=True)
    ordered_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    stopped_at = models.DateTimeField(_("stopped"), null=True, blank=True)
    stopped_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    stop_reason = models.CharField(_("why it was stopped"), max_length=200, blank=True)

    objects = TenantManager.from_queryset(MedicationOrderQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["started_at", "pk"]
        verbose_name = _("medication order")

    def __str__(self):
        return f"{self.written_as} {self.dose}"

    @property
    def is_running(self):
        return self.stopped_at is None

    def due_times(self, day):
        """Every moment this is due on `day`, as aware datetimes.

        A dose due before the order was written is not missed, it never existed; and
        one due after it was stopped is not due.
        """
        if self.kind == DoseKind.PRN:
            return []
        if self.kind == DoseKind.STAT:
            due = [self.started_at] if timezone.localtime(self.started_at).date() == day else []
        else:
            if self.ends_on and day > self.ends_on:
                return []
            zone = timezone.get_current_timezone()
            due = [
                timezone.make_aware(datetime.combine(day, time.fromisoformat(moment)), zone)
                for moment in self.times
            ]
        return [
            when
            for when in due
            if when >= self.started_at and (not self.stopped_at or when < self.stopped_at)
        ]


class DoseStatus(models.TextChoices):
    GIVEN = "given", _("Given")
    REFUSED = "refused", _("Refused")
    WITHHELD = "withheld", _("Withheld")
    MISSED = "missed", _("Not given")


class MedicationDose(StrikeableEntry):
    """One dose, given or not given, by somebody, at a time."""

    order = models.ForeignKey(MedicationOrder, on_delete=models.CASCADE, related_name="doses")
    #: Null for a when-needed dose, which was never due.
    due_at = models.DateTimeField(_("due"), null=True, blank=True)
    recorded_at = models.DateTimeField(_("at"), default=timezone.now)
    status = models.CharField(_("status"), max_length=10, choices=DoseStatus.choices)
    reason = models.CharField(_("reason"), max_length=200, blank=True)
    recorded_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    objects = TenantManager.from_queryset(StrikeableQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["recorded_at", "pk"]
        verbose_name = _("dose")
        constraints = [
            # Two nurses, one chart, one due time: the second entry is refused, because
            # the alternative is a patient given the same injection twice.
            models.UniqueConstraint(
                fields=["tenant", "order", "due_at"],
                condition=Q(struck_at__isnull=True, due_at__isnull=False),
                name="uniq_dose_per_due_time",
            ),
        ]

    def __str__(self):
        return f"{self.order}: {self.get_status_display()}"


# -------------------------------------------------------------- diet and consent


class DietKind(models.TextChoices):
    NORMAL = "normal", _("Normal")
    SOFT = "soft", _("Soft")
    LIQUID = "liquid", _("Liquid")
    DIABETIC = "diabetic", _("Diabetic")
    LOW_SALT = "low_salt", _("Low salt")
    RENAL = "renal", _("Renal")
    HIGH_PROTEIN = "high_protein", _("High protein")
    TUBE = "tube", _("Tube feed")
    NPO = "npo", _("Nothing by mouth")


class DietOrder(TenantOwnedModel):
    """What the kitchen sends. The newest one is in force; the rest are history."""

    admission = models.ForeignKey(Admission, on_delete=models.CASCADE, related_name="diets")
    kind = models.CharField(_("diet"), max_length=15, choices=DietKind.choices)
    instructions = models.CharField(
        _("instructions"), max_length=200, blank=True, help_text=_("Allergies, no beef, small meals.")
    )
    started_at = models.DateTimeField(_("from"), default=timezone.now)
    ended_at = models.DateTimeField(_("until"), null=True, blank=True)
    ordered_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-started_at", "-pk"]
        verbose_name = _("diet order")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "admission"],
                condition=Q(ended_at__isnull=True),
                name="uniq_current_diet_per_admission",
            ),
        ]

    def __str__(self):
        return str(self.get_kind_display())


class ConsentTemplate(TenantOwnedModel):
    """Wording for a consent form, written once by the hospital."""

    name = models.CharField(_("name"), max_length=120)
    body = models.TextField(_("wording"))
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("consent template")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "name"], name="uniq_consenttemplate_name_per_tenant"),
        ]

    def __str__(self):
        return self.name


class ConsentForm(TenantOwnedModel):
    """A consent: printed, signed on paper, and recorded here as signed or refused.

    The wording is copied in. Somebody who signed a form in March agreed to what it
    said in March, whatever the template has been improved to since.
    """

    admission = models.ForeignKey(Admission, on_delete=models.CASCADE, related_name="consents")
    title = models.CharField(_("consent for"), max_length=160)
    body = models.TextField(_("wording"))
    prepared_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    is_refused = models.BooleanField(_("refused"), default=False)
    signed_at = models.DateTimeField(_("signed"), null=True, blank=True)
    signed_by_name = models.CharField(_("signed by"), max_length=150, blank=True)
    signed_by_relation = models.CharField(
        _("relationship"), max_length=60, blank=True, help_text=_("Self, father, wife.")
    )
    witness_name = models.CharField(_("witness"), max_length=150, blank=True)
    scan = models.FileField(
        _("signed copy"),
        upload_to=tenant_upload_to("consents"),
        blank=True,
        validators=[uploads.check_document],
    )
    recorded_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-pk"]
        verbose_name = _("consent form")

    def __str__(self):
        return self.title

    @property
    def is_answered(self):
        return self.signed_at is not None


# --------------------------------------------------------------------- leaving


class SignedDocument(TenantOwnedModel):
    """The signer, copied at the moment of signing, as every document here does it."""

    signed_at = models.DateTimeField(_("signed"), null=True, blank=True)
    signed_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    signer_name = models.CharField(_("signed by"), max_length=160, blank=True)
    signer_qualifications = models.CharField(_("qualifications"), max_length=200, blank=True)
    signer_registration = models.CharField(_("registration"), max_length=40, blank=True)

    class Meta:
        abstract = True

    @property
    def is_signed(self):
        return self.signed_at is not None

    def sign_as(self, doctor, actor=None):
        self.signed_at = timezone.now()
        self.signed_by = actor
        self.signer_name = doctor.display_name
        self.signer_qualifications = doctor.qualifications
        self.signer_registration = doctor.registration_no


class DischargeSummary(SignedDocument):
    """The document the patient carries out. Built from the record, finished by a doctor."""

    admission = models.OneToOneField(Admission, on_delete=models.CASCADE, related_name="summary")
    final_diagnosis = models.TextField(_("final diagnosis"), blank=True)
    history = models.TextField(_("history and findings on admission"), blank=True)
    investigations = models.TextField(_("investigations"), blank=True)
    course = models.TextField(_("course in hospital"), blank=True)
    procedures = models.TextField(_("operations and procedures"), blank=True)
    condition = models.TextField(_("condition on leaving"), blank=True)
    advice = models.TextField(_("advice"), blank=True)
    follow_up_on = models.DateField(_("come back on"), null=True, blank=True)
    follow_up_note = models.CharField(_("follow-up note"), max_length=200, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-pk"]
        verbose_name = _("discharge summary")
        verbose_name_plural = _("discharge summaries")

    def __str__(self):
        return f"Discharge summary for {self.admission}"


class DischargeMedicine(TenantOwnedModel):
    """One medicine to go home with, in words, because the paper has to stand alone."""

    summary = models.ForeignKey(DischargeSummary, on_delete=models.CASCADE, related_name="medicines")
    written_as = models.CharField(_("medicine"), max_length=200)
    dose = models.CharField(_("dose"), max_length=60, blank=True)
    frequency = models.CharField(_("frequency"), max_length=40, blank=True)
    duration = models.CharField(_("duration"), max_length=40, blank=True)
    instructions = models.CharField(_("instructions"), max_length=200, blank=True)
    position = models.PositiveSmallIntegerField(_("order"), default=0)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["position", "pk"]
        verbose_name = _("discharge medicine")

    def __str__(self):
        return self.written_as

    @property
    def directions(self):
        line = " -- ".join(bit for bit in (self.dose, self.frequency, self.duration) if bit)
        return ", ".join(bit for bit in (line, self.instructions) if bit)


class DeathRecord(SignedDocument):
    """One line of the death register, and the certificate printed from it."""

    number = models.CharField(_("certificate number"), max_length=30, blank=True)
    patient = models.OneToOneField("patients.Patient", on_delete=models.PROTECT, related_name="death_record")
    #: Null for somebody who died before there was a bed to admit them to.
    admission = models.OneToOneField(
        Admission, on_delete=models.PROTECT, null=True, blank=True, related_name="death_record"
    )
    died_at = models.DateTimeField(_("date and time of death"))
    immediate_cause = models.CharField(
        _("immediate cause"),
        max_length=200,
        help_text=_("The condition that led directly to death."),
    )
    antecedent_cause = models.CharField(_("due to"), max_length=200, blank=True)
    underlying_cause = models.CharField(
        _("underlying cause"), max_length=200, blank=True, help_text=_("What started it all.")
    )
    other_conditions = models.CharField(_("other conditions that contributed"), max_length=250, blank=True)
    certified_by = models.ForeignKey(
        "staff.Doctor",
        on_delete=models.PROTECT,
        related_name="deaths_certified",
        verbose_name=_("certified by"),
    )

    handed_to = models.CharField(_("body handed to"), max_length=150, blank=True)
    handed_to_relation = models.CharField(_("relationship"), max_length=60, blank=True)
    handed_to_nid = EncryptedCharField(_("their national ID"), max_length=30, blank=True)
    handed_at = models.DateTimeField(_("handed over"), null=True, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-died_at"]
        verbose_name = _("death record")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "number"],
                condition=Q(number__gt=""),
                name="uniq_deathrecord_number_per_tenant",
            ),
        ]

    def __str__(self):
        return f"{self.number} -- {self.patient}"
