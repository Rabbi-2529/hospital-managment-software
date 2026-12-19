"""Phase 10 -- the consultation record.

Four decisions worth stating.

**A consultation is a separate row from the appointment.** The appointment is a plan:
who, with whom, when. The consultation is what happened. Most consultations begin as
an appointment, but a walk-in to Emergency never had one, and an appointment that was
never attended must not leave an empty clinical note behind. One-to-one and optional,
pointing from the consultation to the appointment.

**A diagnosis is a row, not a text field.** Phase 6 loaded ICD-10 precisely so that
"dengue fever" means A90 everywhere. Free text would be faster to type and useless to
count, and the whole point of a coded diagnosis is the counting. Free text survives
alongside, as `clinical_note`, for what no code says.

**A prescription line stores what was written, not a pointer to what the medicine is
today.** Brand, generic, strength and form are copied onto the line at signing. The
pharmacy renaming a product next year must not silently rewrite a prescription
somebody acted on, and a discontinued medicine must still print correctly on a
two-year-old sheet.

**Vitals are their own row with their own time.** A nurse records them before the
doctor is free, and a patient's blood pressure three hours later is a different
reading, not a correction. Keeping them separate is what makes a trend chart possible.
"""

from datetime import date
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core import uploads
from apps.core.models import (
    SoftDeleteMixin,
    TenantManager,
    TenantOwnedModel,
    TenantQuerySet,
)
from apps.core.storage import tenant_upload_to


class ActiveQuerySet(TenantQuerySet):
    def active(self):
        return self.filter(is_active=True)


# ------------------------------------------------------------------ the visit


class ConsultationStatus(models.TextChoices):
    DRAFT = "draft", _("In progress")
    SIGNED = "signed", _("Signed")
    AMENDED = "amended", _("Amended")


class EncounterKind(models.TextChoices):
    OPD = "opd", _("Outpatient")
    EMERGENCY = "emergency", _("Emergency")
    IPD = "ipd", _("Inpatient")
    TELE = "tele", _("Teleconsultation")


class ConsultationQuerySet(TenantQuerySet):
    def signed(self):
        return self.filter(status__in=(ConsultationStatus.SIGNED, ConsultationStatus.AMENDED))

    def drafts(self):
        return self.filter(status=ConsultationStatus.DRAFT)

    def for_patient(self, patient):
        return self.filter(patient=patient).order_by("-seen_at")


class Consultation(SoftDeleteMixin, TenantOwnedModel):
    """One encounter between a patient and a doctor, and everything recorded in it."""

    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="consultations")
    doctor = models.ForeignKey("staff.Doctor", on_delete=models.PROTECT, related_name="consultations")
    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="consultations")
    department = models.ForeignKey(
        "masters.Department",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="consultations",
    )
    #: Optional on purpose: an emergency walk-in never had an appointment.
    appointment = models.OneToOneField(
        "appointments.Appointment",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="consultation",
    )
    kind = models.CharField(
        _("kind"), max_length=15, choices=EncounterKind.choices, default=EncounterKind.OPD
    )
    number = models.CharField(_("number"), max_length=30, blank=True)

    seen_at = models.DateTimeField(_("seen at"), default=timezone.now)

    # ---- the note itself
    chief_complaint = models.TextField(_("chief complaint"), blank=True)
    history_present = models.TextField(_("history of the present illness"), blank=True)
    past_history = models.TextField(_("past history"), blank=True)
    family_history = models.TextField(_("family history"), blank=True)
    personal_history = models.TextField(
        _("personal history"), blank=True, help_text=_("Smoking, alcohol, betel, diet, sleep.")
    )
    examination = models.TextField(_("examination"), blank=True)
    clinical_note = models.TextField(
        _("clinical impression"),
        blank=True,
        help_text=_("What the codes do not say."),
    )
    advice = models.TextField(_("advice"), blank=True)
    referral_to = models.CharField(_("referred to"), max_length=160, blank=True)
    referral_note = models.TextField(_("referral note"), blank=True)

    follow_up_on = models.DateField(_("next visit"), null=True, blank=True)
    follow_up_note = models.CharField(_("next visit note"), max_length=160, blank=True)

    status = models.CharField(
        _("status"),
        max_length=10,
        choices=ConsultationStatus.choices,
        default=ConsultationStatus.DRAFT,
    )
    signed_at = models.DateTimeField(_("signed at"), null=True, blank=True)
    signed_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="consultations_signed",
    )
    amendment_reason = models.TextField(_("why it was amended"), blank=True)

    objects = TenantManager.from_queryset(ConsultationQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-seen_at"]
        verbose_name = _("consultation")
        verbose_name_plural = _("consultations")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "number"],
                condition=models.Q(number__gt=""),
                name="uniq_consultation_number_per_tenant",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "patient", "-seen_at"]),
            models.Index(fields=["tenant", "doctor", "-seen_at"]),
        ]

    def __str__(self):
        return f"{self.number or self.pk} -- {self.patient}"

    def get_absolute_url(self):
        return reverse("emr:detail", kwargs={"pk": self.pk})

    @property
    def is_signed(self):
        return self.status in (ConsultationStatus.SIGNED, ConsultationStatus.AMENDED)

    @property
    def is_editable(self):
        """A signed note is amended, never quietly rewritten."""
        return self.status == ConsultationStatus.DRAFT

    @property
    def status_class(self):
        return {
            ConsultationStatus.DRAFT: "badge-warning",
            ConsultationStatus.SIGNED: "badge-success",
            ConsultationStatus.AMENDED: "badge-info",
        }.get(self.status, "badge-muted")

    @property
    def summary_line(self):
        """One line for a timeline or a list: the diagnosis if there is one."""
        final = [d.label for d in self.diagnoses.all() if d.is_final]
        if final:
            return ", ".join(final)
        provisional = [d.label for d in self.diagnoses.all()]
        if provisional:
            return ", ".join(provisional)
        return (self.chief_complaint or "").splitlines()[0][:120] if self.chief_complaint else ""


# --------------------------------------------------------------------- vitals


class Vitals(TenantOwnedModel):
    """One set of readings, taken at one moment, by whoever took them.

    Height is here as well as weight because BMI needs both and a child's height
    changes; copying the last known height forward would quietly produce a wrong BMI
    for years. Every field is optional: a nurse who only had time for a pulse should
    record the pulse, not nothing.
    """

    patient = models.ForeignKey("patients.Patient", on_delete=models.CASCADE, related_name="vitals")
    consultation = models.ForeignKey(
        Consultation, on_delete=models.CASCADE, null=True, blank=True, related_name="vitals"
    )
    #: Set for readings taken on the ward, where there is no consultation to hang on.
    admission = models.ForeignKey(
        "ipd.Admission", on_delete=models.SET_NULL, null=True, blank=True, related_name="vitals"
    )
    taken_at = models.DateTimeField(_("taken at"), default=timezone.now)
    taken_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="vitals_taken"
    )

    systolic = models.PositiveSmallIntegerField(
        _("systolic"),
        null=True,
        blank=True,
        validators=[MinValueValidator(40), MaxValueValidator(300)],
    )
    diastolic = models.PositiveSmallIntegerField(
        _("diastolic"),
        null=True,
        blank=True,
        validators=[MinValueValidator(20), MaxValueValidator(200)],
    )
    pulse = models.PositiveSmallIntegerField(
        _("pulse"),
        null=True,
        blank=True,
        validators=[MinValueValidator(20), MaxValueValidator(250)],
    )
    temperature = models.DecimalField(
        _("temperature"),
        max_digits=4,
        decimal_places=1,
        null=True,
        blank=True,
        help_text=_("Degrees Fahrenheit."),
        validators=[MinValueValidator(Decimal("85")), MaxValueValidator(Decimal("112"))],
    )
    respiratory_rate = models.PositiveSmallIntegerField(
        _("respiratory rate"),
        null=True,
        blank=True,
        validators=[MinValueValidator(5), MaxValueValidator(80)],
    )
    spo2 = models.PositiveSmallIntegerField(
        _("SpO2"),
        null=True,
        blank=True,
        validators=[MinValueValidator(40), MaxValueValidator(100)],
    )
    weight_kg = models.DecimalField(
        _("weight (kg)"),
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.3")), MaxValueValidator(Decimal("400"))],
    )
    height_cm = models.DecimalField(
        _("height (cm)"),
        max_digits=5,
        decimal_places=1,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("20")), MaxValueValidator(Decimal("260"))],
    )
    blood_sugar = models.DecimalField(
        _("blood sugar"),
        max_digits=5,
        decimal_places=1,
        null=True,
        blank=True,
        help_text=_("mmol/L."),
    )
    blood_sugar_timing = models.CharField(
        _("sugar taken"),
        max_length=20,
        blank=True,
        help_text=_("Fasting, random, two hours after food."),
    )
    note = models.CharField(_("note"), max_length=200, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-taken_at"]
        verbose_name = _("vitals")
        verbose_name_plural = _("vitals")
        indexes = [models.Index(fields=["tenant", "patient", "-taken_at"])]

    def __str__(self):
        return f"{self.patient} at {timezone.localtime(self.taken_at):%d %b %Y %H:%M}"

    def clean(self):
        if self.systolic and self.diastolic and self.diastolic >= self.systolic:
            raise ValidationError({"diastolic": _("The lower reading has to be below the upper one.")})

    @property
    def bmi(self):
        """Body mass index, or None. Computed, never stored.

        A stored BMI is a third number that can disagree with the two it came from,
        and it would need recomputing every time either was corrected.
        """
        if not self.weight_kg or not self.height_cm:
            return None
        try:
            metres = Decimal(self.height_cm) / Decimal("100")
            return (Decimal(self.weight_kg) / (metres * metres)).quantize(Decimal("0.1"))
        except (InvalidOperation, ZeroDivisionError):
            return None

    @property
    def bmi_band(self):
        """The WHO Asian cut-offs, which is the relevant set in Bangladesh.

        The standard thresholds (25 overweight, 30 obese) understate risk in South
        Asian populations; WHO publishes 23 and 27.5 for exactly this reason. A
        system used in Dhaka that flagged a BMI of 26 as merely "overweight" would
        be giving the wrong advice to most of its patients.
        """
        value = self.bmi
        if value is None:
            return ""
        if value < Decimal("18.5"):
            return _("underweight")
        if value < Decimal("23"):
            return _("healthy")
        if value < Decimal("27.5"):
            return _("overweight")
        return _("obese")

    @property
    def blood_pressure(self):
        if self.systolic and self.diastolic:
            return f"{self.systolic}/{self.diastolic}"
        return ""

    @property
    def is_concerning(self):
        """Readings that should catch a doctor's eye on the way past.

        Deliberately a wide net and deliberately not called "critical": this colours
        a number on a screen, it does not raise an alarm, and nothing clinical should
        ever turn on it.
        """
        if self.systolic and (self.systolic >= 180 or self.systolic < 90):
            return True
        if self.diastolic and (self.diastolic >= 110 or self.diastolic < 60):
            return True
        if self.spo2 and self.spo2 < 94:
            return True
        if self.pulse and (self.pulse > 120 or self.pulse < 50):
            return True
        if self.temperature and self.temperature >= Decimal("102"):
            return True
        return False

    def as_row(self):
        """Flat dict for the trend chart and the vitals table."""
        return {
            "taken_at": self.taken_at,
            "systolic": self.systolic,
            "diastolic": self.diastolic,
            "pulse": self.pulse,
            "temperature": float(self.temperature) if self.temperature else None,
            "spo2": self.spo2,
            "weight": float(self.weight_kg) if self.weight_kg else None,
            "bmi": float(self.bmi) if self.bmi else None,
        }


# ------------------------------------------------------------------ diagnosis


class DiagnosisCertainty(models.TextChoices):
    PROVISIONAL = "provisional", _("Provisional")
    FINAL = "final", _("Final")
    DIFFERENTIAL = "differential", _("Differential")
    RULED_OUT = "ruled_out", _("Ruled out")


class ConsultationDiagnosis(TenantOwnedModel):
    """An ICD-10 code attached to a consultation, with how sure the doctor is.

    `coded` is nullable so a doctor is never blocked by a missing code -- they write
    the words and the catalogue catches up later. But the words alone are not
    countable, which is the whole reason the codes are there.
    """

    consultation = models.ForeignKey(Consultation, on_delete=models.CASCADE, related_name="diagnoses")
    coded = models.ForeignKey(
        "masters.Diagnosis",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="consultation_diagnoses",
    )
    text = models.CharField(
        _("diagnosis"),
        max_length=200,
        blank=True,
        help_text=_("Used when nothing in the catalogue fits."),
    )
    certainty = models.CharField(
        _("certainty"),
        max_length=15,
        choices=DiagnosisCertainty.choices,
        default=DiagnosisCertainty.PROVISIONAL,
    )
    is_primary = models.BooleanField(_("primary"), default=False)
    note = models.CharField(_("note"), max_length=200, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-is_primary", "pk"]
        verbose_name = _("diagnosis")
        verbose_name_plural = _("diagnoses")

    def __str__(self):
        return self.label

    def clean(self):
        if not self.coded_id and not self.text.strip():
            raise ValidationError(_("Pick a code or write the diagnosis."))

    @property
    def label(self):
        if self.coded_id:
            return f"{self.coded.code} {self.coded.title}"
        return self.text

    @property
    def is_final(self):
        return self.certainty == DiagnosisCertainty.FINAL


# --------------------------------------------------------------- prescription


class Route(models.TextChoices):
    ORAL = "oral", _("By mouth")
    IV = "iv", _("Intravenous")
    IM = "im", _("Intramuscular")
    SC = "sc", _("Subcutaneous")
    TOPICAL = "topical", _("Topical")
    INHALED = "inhaled", _("Inhaled")
    EYE = "eye", _("Into the eye")
    EAR = "ear", _("Into the ear")
    NASAL = "nasal", _("Nasal")
    RECTAL = "rectal", _("Rectal")
    VAGINAL = "vaginal", _("Vaginal")
    SUBLINGUAL = "sublingual", _("Under the tongue")


#: The frequencies a Bangladeshi prescription actually uses, in the notation
#: handwritten here: 1+0+1 is morning and night, 0+0+1 is at night only. Offering a
#: dropdown of these beats making a doctor type "twice daily" six hundred times a week.
COMMON_FREQUENCIES = [
    ("1+0+0", _("1+0+0 -- morning")),
    ("0+0+1", _("0+0+1 -- night")),
    ("1+0+1", _("1+0+1 -- morning and night")),
    ("1+1+1", _("1+1+1 -- three times a day")),
    ("1+1+1+1", _("1+1+1+1 -- four times a day")),
    ("0+1+0", _("0+1+0 -- midday")),
    ("sos", _("As needed")),
    ("stat", _("At once, one dose")),
    ("weekly", _("Once a week")),
]


class Prescription(TenantOwnedModel):
    """The sheet a patient leaves with.

    Separate from the consultation because a patient can leave with a prescription
    and no written note (a repeat), and because the pharmacy needs something to point
    at that is not the whole clinical record.
    """

    consultation = models.OneToOneField(
        Consultation, on_delete=models.CASCADE, related_name="prescription", null=True, blank=True
    )
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="prescriptions")
    doctor = models.ForeignKey("staff.Doctor", on_delete=models.PROTECT, related_name="prescriptions")
    number = models.CharField(_("number"), max_length=30, blank=True)
    written_at = models.DateTimeField(_("written at"), default=timezone.now)
    note = models.TextField(_("note to the pharmacy"), blank=True)
    is_dispensed = models.BooleanField(_("dispensed"), default=False)
    dispensed_at = models.DateTimeField(_("dispensed at"), null=True, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-written_at"]
        verbose_name = _("prescription")
        verbose_name_plural = _("prescriptions")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "number"],
                condition=models.Q(number__gt=""),
                name="uniq_prescription_number_per_tenant",
            ),
        ]

    def __str__(self):
        return self.number or f"Rx {self.pk}"

    def get_absolute_url(self):
        return reverse("emr:prescription_print", kwargs={"pk": self.pk})


class PrescriptionItem(TenantOwnedModel):
    """One line of a prescription, written down rather than pointed at.

    `medicine` is kept so the pharmacy can dispense without guessing and so a
    "what do we prescribe most" report is possible. But the printed words come from
    the copied columns, because a prescription is a document: what it said on the day
    it was signed is what it says forever.
    """

    prescription = models.ForeignKey(Prescription, on_delete=models.CASCADE, related_name="items")
    medicine = models.ForeignKey(
        "masters.Medicine",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="prescription_items",
    )
    #: Copied at signing, deliberately.
    written_as = models.CharField(_("medicine"), max_length=200)
    generic_name = models.CharField(_("generic"), max_length=160, blank=True)

    dose = models.CharField(_("dose"), max_length=60, blank=True)
    frequency = models.CharField(_("frequency"), max_length=40, blank=True)
    duration = models.CharField(_("duration"), max_length=40, blank=True)
    route = models.CharField(_("route"), max_length=15, choices=Route.choices, default=Route.ORAL)
    instructions = models.CharField(_("instructions"), max_length=200, blank=True)
    quantity = models.PositiveIntegerField(_("quantity"), null=True, blank=True)
    position = models.PositiveSmallIntegerField(_("order"), default=0)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["position", "pk"]
        verbose_name = _("prescription line")
        verbose_name_plural = _("prescription lines")

    def __str__(self):
        return self.written_as

    @property
    def directions(self):
        """The line under the medicine name, as it prints."""
        bits = [self.dose, self.frequency, self.duration]
        line = " -- ".join(b for b in bits if b)
        if self.route and self.route != Route.ORAL:
            line = f"{line} ({self.get_route_display()})" if line else self.get_route_display()
        if self.instructions:
            line = f"{line}, {self.instructions}" if line else self.instructions
        return line


class PrescriptionTemplate(TenantOwnedModel):
    """A doctor's saved set of lines: "the usual for an uncomplicated UTI".

    Belongs to a doctor, not to the hospital. One consultant's standard regimen is
    not another's, and a shared editable list would become a disagreement nobody
    wants to have. `is_shared` lets a doctor offer theirs to the department anyway.
    """

    doctor = models.ForeignKey(
        "staff.Doctor", on_delete=models.CASCADE, related_name="prescription_templates"
    )
    name = models.CharField(_("name"), max_length=120)
    note = models.CharField(_("note"), max_length=200, blank=True)
    #: [{written_as, generic_name, dose, frequency, duration, route, instructions}]
    lines = models.JSONField(_("lines"), default=list, blank=True)
    is_shared = models.BooleanField(
        _("offer to colleagues"),
        default=False,
        help_text=_("Others can use it; only you can change it."),
    )
    is_active = models.BooleanField(_("active"), default=True)
    times_used = models.PositiveIntegerField(_("times used"), default=0)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-times_used", "name"]
        verbose_name = _("prescription template")
        verbose_name_plural = _("prescription templates")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "doctor", "name"], name="uniq_rxtemplate_name_per_doctor"
            ),
        ]

    def __str__(self):
        return self.name


class FavouriteMedicine(TenantOwnedModel):
    """What this doctor reaches for, so the picker offers it first.

    Kept as a count rather than a starred list, because a list has to be curated and
    a count curates itself: prescribe something twenty times and it rises.
    """

    doctor = models.ForeignKey("staff.Doctor", on_delete=models.CASCADE, related_name="favourites")
    medicine = models.ForeignKey("masters.Medicine", on_delete=models.CASCADE, related_name="favourited_by")
    times_used = models.PositiveIntegerField(_("times used"), default=0)
    last_used_at = models.DateTimeField(_("last used"), null=True, blank=True)
    #: The doctor's own usual directions for this medicine.
    dose = models.CharField(_("dose"), max_length=60, blank=True)
    frequency = models.CharField(_("frequency"), max_length=40, blank=True)
    duration = models.CharField(_("duration"), max_length=40, blank=True)
    instructions = models.CharField(_("instructions"), max_length=200, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-times_used"]
        verbose_name = _("favourite medicine")
        verbose_name_plural = _("favourite medicines")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "doctor", "medicine"], name="uniq_favourite_per_doctor"
            ),
        ]

    def __str__(self):
        return f"{self.doctor} / {self.medicine}"


# -------------------------------------------------------------- what was asked for


class InvestigationStatus(models.TextChoices):
    ORDERED = "ordered", _("Ordered")
    SENT = "sent", _("Sent to the department")
    DONE = "done", _("Result in")
    CANCELLED = "cancelled", _("Cancelled")


class Investigation(TenantOwnedModel):
    """Something the doctor wants done: a test, a scan, a procedure.

    This is the EMR's own record of the request. The laboratory turns one of these into
    an order, and imaging into a study, and each marks it done when the result is out.
    Keeping the request here means a consultation printed today still shows what was
    asked for even if the lab never received it -- which is exactly the gap worth
    being able to see.
    """

    consultation = models.ForeignKey(Consultation, on_delete=models.CASCADE, related_name="investigations")
    #: Set when the lab (Phase 11) picks it up. A string reference rather than an FK
    #: in the other direction, so `apps.emr` does not have to know `apps.lab` exists.
    lab_order = models.ForeignKey(
        "lab.LabOrder",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="investigations",
    )
    lab_test = models.ForeignKey(
        "lab.LabTest",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="investigations",
    )
    imaging_procedure = models.ForeignKey(
        "radiology.ImagingProcedure",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="investigations",
    )
    imaging_study = models.ForeignKey(
        "radiology.ImagingStudy",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="investigations",
    )
    text = models.CharField(_("investigation"), max_length=200)
    urgency = models.CharField(
        _("urgency"),
        max_length=10,
        choices=[("routine", _("Routine")), ("urgent", _("Urgent")), ("stat", _("At once"))],
        default="routine",
    )
    note = models.CharField(_("note"), max_length=200, blank=True)
    status = models.CharField(
        _("status"),
        max_length=12,
        choices=InvestigationStatus.choices,
        default=InvestigationStatus.ORDERED,
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("investigation")
        verbose_name_plural = _("investigations")

    def __str__(self):
        return self.text

    @property
    def is_sent(self):
        """A department has it. From here it cannot be edited out of the note."""
        return bool(self.lab_order_id or self.imaging_study_id)

    @property
    def choice(self):
        """What the note's one test-or-scan box posts for this line: `lab:3`, `img:7`."""
        if self.lab_test_id:
            return f"lab:{self.lab_test_id}"
        return f"img:{self.imaging_procedure_id}" if self.imaging_procedure_id else ""


# --------------------------------------------------------------- certificates


class CertificateKind(models.TextChoices):
    SICK_LEAVE = "sick_leave", _("Sick leave")
    FITNESS = "fitness", _("Fit to work")
    MEDICAL = "medical", _("Medical certificate")
    REFERRAL = "referral", _("Referral letter")


class Certificate(TenantOwnedModel):
    """A signed letter on the hospital's letterhead.

    Stored rather than generated on the fly every time, because a certificate is a
    document somebody is holding: it has a number, it can be checked, and what it
    said must not change when the doctor's title does.
    """

    consultation = models.ForeignKey(
        Consultation, on_delete=models.CASCADE, null=True, blank=True, related_name="certificates"
    )
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="certificates")
    doctor = models.ForeignKey("staff.Doctor", on_delete=models.PROTECT, related_name="certificates")
    kind = models.CharField(_("kind"), max_length=15, choices=CertificateKind.choices)
    number = models.CharField(_("number"), max_length=30, blank=True)
    issued_on = models.DateField(_("issued"), default=date.today)
    from_date = models.DateField(_("from"), null=True, blank=True)
    to_date = models.DateField(_("to"), null=True, blank=True)
    diagnosis_text = models.CharField(_("diagnosis as written"), max_length=200, blank=True)
    body = models.TextField(_("body"), blank=True)
    #: Copied, so the letter keeps saying what it said.
    doctor_name = models.CharField(_("doctor as printed"), max_length=160, blank=True)
    doctor_qualifications = models.CharField(_("qualifications"), max_length=200, blank=True)
    doctor_registration = models.CharField(_("registration"), max_length=40, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-issued_on", "-pk"]
        verbose_name = _("certificate")
        verbose_name_plural = _("certificates")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "number"],
                condition=models.Q(number__gt=""),
                name="uniq_certificate_number_per_tenant",
            ),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} -- {self.patient}"

    def get_absolute_url(self):
        return reverse("emr:certificate_print", kwargs={"pk": self.pk})

    def clean(self):
        if self.from_date and self.to_date and self.to_date < self.from_date:
            raise ValidationError({"to_date": _("The last day cannot be before the first.")})

    @property
    def days(self):
        if self.from_date and self.to_date:
            return (self.to_date - self.from_date).days + 1
        return None


class ConsultationAttachment(TenantOwnedModel):
    """A file brought in or produced during the visit: an old report, an ECG strip."""

    consultation = models.ForeignKey(Consultation, on_delete=models.CASCADE, related_name="attachments")
    title = models.CharField(_("title"), max_length=160)
    file = models.FileField(
        _("file"), upload_to=tenant_upload_to("consultations"), validators=[uploads.check_document]
    )
    note = models.CharField(_("note"), max_length=200, blank=True)
    uploaded_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-pk"]
        verbose_name = _("attachment")
        verbose_name_plural = _("attachments")

    def __str__(self):
        return self.title


class ClinicalNoteTemplate(TenantOwnedModel):
    """Boilerplate for a note's long text fields.

    A hospital's templates are its own, so this is tenant-owned like everything else;
    scoping further, to a department, is a filter rather than a second kind of
    ownership.
    """

    name = models.CharField(_("name"), max_length=120)
    field = models.CharField(
        _("fills in"),
        max_length=30,
        choices=[
            ("chief_complaint", _("Chief complaint")),
            ("history_present", _("History of the present illness")),
            ("examination", _("Examination")),
            ("advice", _("Advice")),
        ],
    )
    body = models.TextField(_("text"))
    department = models.ForeignKey(
        "masters.Department", on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["field", "name"]
        verbose_name = _("note template")
        verbose_name_plural = _("note templates")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "field", "name"], name="uniq_notetemplate_name_per_field"
            ),
        ]

    def __str__(self):
        return self.name
