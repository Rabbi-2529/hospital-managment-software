"""The operation theatre.

An operation is asked for by a surgeon, booked into a theatre, checked, done, and
written up. The checking is the point: the three WHO pauses are rows in the database
with a name and a time on them, and the state of the operation cannot move past one
that has not happened.
"""

from datetime import timedelta
from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TenantManager, TenantOwnedModel, TenantQuerySet
from apps.ipd.models import SignedDocument

ZERO = Decimal("0.00")


class ActiveQuerySet(TenantQuerySet):
    def active(self):
        return self.filter(is_active=True)


def _user(**kwargs):
    return models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+", **kwargs
    )


# ------------------------------------------------------------------------ lists


class Theatre(TenantOwnedModel):
    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="theatres")
    name = models.CharField(_("name"), max_length=60)
    turnover_minutes = models.PositiveSmallIntegerField(
        _("cleaning between cases"), default=30, help_text=_("Minutes kept free after each operation.")
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("theatre")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "branch", "name"], name="uniq_theatre_name"),
        ]

    def __str__(self):
        return self.name


class Procedure(TenantOwnedModel):
    """An operation the hospital does, how long it takes and what it costs."""

    name = models.CharField(_("name"), max_length=160)
    department = models.ForeignKey(
        "masters.Department", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    minutes = models.PositiveSmallIntegerField(
        _("usual length"), default=60, validators=[MinValueValidator(5)], help_text=_("Minutes.")
    )
    service = models.ForeignKey(
        "masters.Service",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("price list entry"),
        help_text=_("The package price comes from here."),
    )
    includes_items = models.BooleanField(
        _("price includes what is used"),
        default=True,
        help_text=_("Sutures, drugs and dressings. Implants are always charged on top."),
    )
    has_side = models.BooleanField(
        _("has a left and a right"), default=False, help_text=_("The side must be chosen to book it.")
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("operation")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "name"], name="uniq_procedure_name_per_tenant"),
        ]

    def __str__(self):
        return self.name


class Stage(models.TextChoices):
    """In order. `Stage.values` is the sequence the operation has to go through."""

    PRE_OP = "pre_op", _("Before leaving the ward")
    SIGN_IN = "sign_in", _("Sign in, before anaesthesia")
    TIME_OUT = "time_out", _("Time out, before the first cut")
    SIGN_OUT = "sign_out", _("Sign out, before leaving theatre")


class ChecklistItem(TenantOwnedModel):
    stage = models.CharField(_("when"), max_length=10, choices=Stage.choices)
    text = models.CharField(_("check"), max_length=200)
    position = models.PositiveSmallIntegerField(_("order"), default=0)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["stage", "position", "pk"]
        verbose_name = _("checklist item")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "stage", "text"], name="uniq_checklistitem"),
        ]

    def __str__(self):
        return self.text


# ---------------------------------------------------------------- one operation


class SurgeryStatus(models.TextChoices):
    REQUESTED = "requested", _("Waiting for a time")
    BOOKED = "booked", _("Booked")
    IN_THEATRE = "in_theatre", _("In theatre")
    DONE = "done", _("Done")
    CANCELLED = "cancelled", _("Cancelled")


class Urgency(models.TextChoices):
    ELECTIVE = "elective", _("Planned")
    URGENT = "urgent", _("Urgent")
    EMERGENCY = "emergency", _("Emergency")


class Side(models.TextChoices):
    LEFT = "left", _("Left")
    RIGHT = "right", _("Right")
    BOTH = "both", _("Both")


class Anaesthesia(models.TextChoices):
    GENERAL = "general", _("General")
    SPINAL = "spinal", _("Spinal")
    EPIDURAL = "epidural", _("Epidural")
    BLOCK = "block", _("Nerve block")
    SEDATION = "sedation", _("Sedation")
    LOCAL = "local", _("Local")


class SurgeryQuerySet(TenantQuerySet):
    def done(self):
        return self.filter(status=SurgeryStatus.DONE)

    def on_the_table(self):
        return self.filter(status=SurgeryStatus.IN_THEATRE)

    def holding_a_slot(self):
        return self.filter(status__in=[SurgeryStatus.BOOKED, SurgeryStatus.IN_THEATRE])

    def overlapping(self, start, end):
        return self.filter(starts_at__lt=end, ends_at__gt=start)

    def for_stay(self, admission):
        """This stay's operations, and the ones still to come that were asked for before it.

        An operation is tied to a stay when it starts, so until then one asked for in
        emergency or planned in the clinic has only the patient in common.
        """
        theirs = Q(admission=admission)
        if admission.is_in_house:
            waiting = [SurgeryStatus.REQUESTED, SurgeryStatus.BOOKED]
            theirs |= Q(patient=admission.patient, admission=None, status__in=waiting)
        return self.filter(theirs)


class Surgery(TenantOwnedModel):
    number = models.CharField(_("number"), max_length=30, blank=True)
    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="surgeries")
    #: Filled in when they come in. An operation can be planned weeks before that.
    admission = models.ForeignKey(
        "ipd.Admission", on_delete=models.PROTECT, null=True, blank=True, related_name="surgeries"
    )
    procedure = models.ForeignKey(
        Procedure, on_delete=models.PROTECT, related_name="surgeries", verbose_name=_("operation")
    )
    surgeon = models.ForeignKey(
        "staff.Doctor", on_delete=models.PROTECT, related_name="surgeries", verbose_name=_("surgeon")
    )
    diagnosis = models.CharField(_("diagnosis"), max_length=250)
    urgency = models.CharField(_("urgency"), max_length=10, choices=Urgency.choices, default=Urgency.ELECTIVE)
    side = models.CharField(_("side"), max_length=6, choices=Side.choices, blank=True)
    anaesthesia = models.CharField(
        _("anaesthesia"), max_length=10, choices=Anaesthesia.choices, default=Anaesthesia.GENERAL
    )
    asa_grade = models.PositiveSmallIntegerField(
        _("ASA grade"),
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(6)],
        help_text=_("1 is healthy, 5 is not expected to live without the operation."),
    )
    needs = models.CharField(
        _("needs"), max_length=250, blank=True, help_text=_("Blood, an ICU bed after, special equipment.")
    )

    status = models.CharField(
        _("status"), max_length=10, choices=SurgeryStatus.choices, default=SurgeryStatus.REQUESTED
    )
    theatre = models.ForeignKey(
        Theatre, on_delete=models.PROTECT, null=True, blank=True, related_name="surgeries"
    )
    starts_at = models.DateTimeField(_("starts"), null=True, blank=True)
    ends_at = models.DateTimeField(_("ends"), null=True, blank=True)
    #: Why it was last put off, or called off. Kept after it is booked again.
    delay_reason = models.CharField(_("put off because"), max_length=200, blank=True)
    times_put_off = models.PositiveSmallIntegerField(default=0)

    consent = models.ForeignKey(
        "ipd.ConsentForm", on_delete=models.PROTECT, null=True, blank=True, related_name="surgeries"
    )
    consent_waiver = models.CharField(
        _("why there is no consent"),
        max_length=250,
        blank=True,
        help_text=_("Only for an emergency in somebody who cannot sign and has nobody here."),
    )

    started_at = models.DateTimeField(_("went in"), null=True, blank=True)
    finished_at = models.DateTimeField(_("came out"), null=True, blank=True)
    #: The package price on the day, so a later price list does not change this bill.
    price = models.DecimalField(_("price"), max_digits=12, decimal_places=2, default=0)
    requested_by = _user()

    objects = TenantManager.from_queryset(SurgeryQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-starts_at", "-pk"]
        verbose_name = _("operation booking")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "number"], condition=Q(number__gt=""), name="uniq_surgery_number_per_tenant"
            ),
        ]
        indexes = [models.Index(fields=["tenant", "theatre", "starts_at"])]
        permissions = [
            ("book_surgery", "Can give an operation a theatre and a time"),
            ("run_surgery", "Can run the checks and start and finish an operation"),
        ]

    def __str__(self):
        return f"{self.number} {self.title}".strip()

    @property
    def title(self):
        return f"{self.procedure.name}, {self.get_side_display()}" if self.side else self.procedure.name

    @property
    def status_class(self):
        return {
            SurgeryStatus.REQUESTED: "badge-warning",
            SurgeryStatus.BOOKED: "badge-info",
            SurgeryStatus.IN_THEATRE: "badge-danger",
            SurgeryStatus.DONE: "badge-success",
            SurgeryStatus.CANCELLED: "badge-muted",
        }[self.status]

    @property
    def is_open(self):
        return self.status not in (SurgeryStatus.DONE, SurgeryStatus.CANCELLED)

    @property
    def busy_until(self):
        """When the theatre is really free: an operation that overruns holds it."""
        if self.status == SurgeryStatus.IN_THEATRE:
            return max(self.ends_at, timezone.now())
        return self.finished_at or self.ends_at

    @property
    def minutes_taken(self):
        if not self.started_at or not self.finished_at:
            return None
        return int((self.finished_at - self.started_at) / timedelta(minutes=1))


class TeamRole(models.TextChoices):
    ASSISTANT = "assistant", _("Assistant surgeon")
    ANAESTHETIST = "anaesthetist", _("Anaesthetist")
    SCRUB = "scrub", _("Scrub nurse")
    CIRCULATING = "circulating", _("Circulating nurse")
    TECHNICIAN = "technician", _("Technician")


class TeamMember(TenantOwnedModel):
    surgery = models.ForeignKey(Surgery, on_delete=models.CASCADE, related_name="team")
    person = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="theatre_duties")
    role = models.CharField(_("as"), max_length=12, choices=TeamRole.choices)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("team member")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "surgery", "person"], name="uniq_teammember"),
        ]

    def __str__(self):
        return f"{self.person.full_name} ({self.get_role_display()})"


class StageCheck(TenantOwnedModel):
    """One pause that happened: what was asked, what was answered, by whom and when."""

    surgery = models.ForeignKey(Surgery, on_delete=models.CASCADE, related_name="checks")
    stage = models.CharField(_("stage"), max_length=10, choices=Stage.choices)
    #: [{"text", "ok"}], copied, so a later change to the list does not rewrite this one.
    answers = models.JSONField(default=list)
    note = models.CharField(_("what was not done, and why"), max_length=250, blank=True)
    checked_at = models.DateTimeField(_("checked"), default=timezone.now)
    checked_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["checked_at"]
        verbose_name = _("safety check")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "surgery", "stage"], name="uniq_stagecheck"),
        ]

    def __str__(self):
        return f"{self.surgery.number} {self.get_stage_display()}"


class SurgeryItem(TenantOwnedModel):
    """Something from the store that went into an operation. Putting it back is a second
    row with the quantity below nought, because the first one may already be on a bill."""

    surgery = models.ForeignKey(Surgery, on_delete=models.CASCADE, related_name="items")
    store = models.ForeignKey("pharmacy.Store", on_delete=models.PROTECT, related_name="+")
    medicine = models.ForeignKey("masters.Medicine", on_delete=models.PROTECT, related_name="+")
    batch = models.ForeignKey("pharmacy.Batch", on_delete=models.PROTECT, related_name="theatre_items")
    quantity = models.IntegerField(_("units"))
    unit_price = models.DecimalField(_("price"), max_digits=10, decimal_places=2)
    is_implant = models.BooleanField(_("implant"), default=False)
    serial_no = models.CharField(
        _("serial or lot number"), max_length=80, blank=True, help_text=_("From the sticker on the implant.")
    )
    is_chargeable = models.BooleanField(default=True)
    put_back_of = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="put_back"
    )
    used_at = models.DateTimeField(_("when"), default=timezone.now)
    used_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("item used in theatre")

    def __str__(self):
        return f"{self.medicine} x {self.quantity}"

    @property
    def left_to_put_back(self):
        return self.quantity + sum(row.quantity for row in self.put_back.all())


class OperationNote(SignedDocument):
    """The surgeon's account. Locked once signed."""

    surgery = models.OneToOneField(Surgery, on_delete=models.CASCADE, related_name="note")
    diagnosis_after = models.CharField(_("diagnosis after operating"), max_length=250, blank=True)
    done = models.TextField(_("operation done"), blank=True)
    findings = models.TextField(_("findings"), blank=True)
    technique = models.TextField(_("how it was done"), blank=True)
    anaesthetic = models.TextField(_("anaesthetic notes"), blank=True)
    blood_loss_ml = models.PositiveIntegerField(_("blood loss (ml)"), null=True, blank=True)
    specimens = models.CharField(_("specimens sent"), max_length=250, blank=True)
    complications = models.CharField(_("complications"), max_length=250, blank=True)
    orders = models.TextField(
        _("orders for the ward"),
        blank=True,
        help_text=_("Goes on their ward file when you sign. Order medicines there as well."),
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-pk"]
        verbose_name = _("operation note")

    def __str__(self):
        return f"Note for {self.surgery}"
