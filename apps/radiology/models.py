"""Imaging: what can be taken, what was asked for, and what the radiologist said.

The unit here is a **study**: one procedure on one patient with one number. A doctor
asking for a chest film and an ultrasound has asked for two studies, because they
happen on two machines, at two times, and are reported by two people. Wrapping both
in an "order" would give the order a status that is true of neither.
"""

from datetime import timedelta
from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core import uploads
from apps.core.models import TenantManager, TenantOwnedModel, TenantQuerySet
from apps.core.storage import tenant_upload_to
from apps.masters.models import ActiveQuerySet

# ------------------------------------------------------------- what we offer


class Modality(TenantOwnedModel):
    """A way of taking a picture: X-ray, ultrasound, CT, MRI, ECG."""

    name = models.CharField(_("name"), max_length=80)
    code = models.CharField(
        _("code"),
        max_length=10,
        help_text=_("The usual short form: XR, US, CT, MR, ECG."),
    )
    uses_radiation = models.BooleanField(
        _("uses ionising radiation"),
        default=False,
        help_text=_("Ticked for X-ray and CT. The technician is then asked about pregnancy."),
    )
    position = models.PositiveSmallIntegerField(_("order"), default=0)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["position", "name"]
        verbose_name = _("modality")
        verbose_name_plural = _("modalities")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_modality_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class Machine(TenantOwnedModel):
    """One physical machine or room, because that is what gets double-booked."""

    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="imaging_machines")
    modality = models.ForeignKey(Modality, on_delete=models.PROTECT, related_name="machines")
    name = models.CharField(_("name"), max_length=80, help_text=_("e.g. CT room, X-ray 1."))
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["modality__position", "name"]
        verbose_name = _("imaging machine")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "branch", "name"], name="uniq_machine_name_per_branch"),
        ]

    def __str__(self):
        return self.name


class ImagingProcedure(TenantOwnedModel):
    """One thing a doctor can ask for: "X-ray chest P/A view", "CT abdomen with contrast"."""

    modality = models.ForeignKey(Modality, on_delete=models.PROTECT, related_name="procedures")
    name = models.CharField(_("name"), max_length=160)
    code = models.CharField(_("code"), max_length=20)
    body_part = models.CharField(_("body part"), max_length=60, blank=True)
    #: The price lives on the service and nowhere else, as it does for a lab test.
    service = models.ForeignKey(
        "masters.Service",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="imaging_procedures",
        help_text=_("What is billed when this is done."),
    )
    uses_contrast = models.BooleanField(_("uses contrast"), default=False)
    preparation = models.CharField(
        _("preparation"),
        max_length=250,
        blank=True,
        help_text=_("What the patient is told beforehand: fasting, full bladder."),
    )
    duration_minutes = models.PositiveSmallIntegerField(
        _("minutes on the machine"),
        default=15,
        validators=[MinValueValidator(5), MaxValueValidator(480)],
    )
    turnaround_hours = models.PositiveSmallIntegerField(
        _("report within (hours)"), default=24, validators=[MinValueValidator(1)]
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["modality__position", "name"]
        verbose_name = _("imaging procedure")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_imagingprocedure_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class ReportTemplate(TenantOwnedModel):
    """A normal report to start from. Most films are normal, and typing it again is waste."""

    name = models.CharField(_("name"), max_length=120)
    modality = models.ForeignKey(Modality, on_delete=models.CASCADE, related_name="templates")
    procedure = models.ForeignKey(
        ImagingProcedure,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="templates",
        help_text=_("Blank to offer it for everything on this modality."),
    )
    technique = models.TextField(_("technique"), blank=True)
    findings = models.TextField(_("findings"), blank=True)
    impression = models.TextField(_("impression"), blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("report template")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "name"], name="uniq_reporttemplate_name_per_tenant"),
        ]

    def __str__(self):
        return self.name


# ------------------------------------------------------------------ the study


class StudyStatus(models.TextChoices):
    ORDERED = "ordered", _("Ordered")
    SCHEDULED = "scheduled", _("Booked")
    IN_PROGRESS = "in_progress", _("On the machine")
    PERFORMED = "performed", _("To report")
    DRAFTED = "drafted", _("Report drafted")
    REPORTED = "reported", _("Reported")
    CANCELLED = "cancelled", _("Cancelled")


#: Before the pictures exist. Only these can be cancelled or moved to another time.
WAITING_STATUSES = (StudyStatus.ORDERED, StudyStatus.SCHEDULED)
TO_REPORT_STATUSES = (StudyStatus.PERFORMED, StudyStatus.DRAFTED)
OPEN_STATUSES = (*WAITING_STATUSES, StudyStatus.IN_PROGRESS, *TO_REPORT_STATUSES)


class Urgency(models.TextChoices):
    ROUTINE = "routine", _("Routine")
    URGENT = "urgent", _("Urgent")
    STAT = "stat", _("At once")


class PregnancyCheck(models.TextChoices):
    NOT_ASKED = "", _("Not asked")
    NOT_APPLICABLE = "not_applicable", _("Does not apply")
    NOT_PREGNANT = "not_pregnant", _("Not pregnant")
    POSSIBLE = "possible", _("Could be pregnant")
    PREGNANT = "pregnant", _("Pregnant")


class StudyQuerySet(TenantQuerySet):
    def open(self):
        return self.filter(status__in=OPEN_STATUSES)

    def waiting(self):
        return self.filter(status__in=WAITING_STATUSES)

    def to_report(self):
        return self.filter(status__in=TO_REPORT_STATUSES)

    def reported(self):
        return self.filter(status=StudyStatus.REPORTED)

    def overdue(self):
        """Pictures taken, report promised, promise passed."""
        return self.to_report().filter(due_at__lt=timezone.now())


class ImagingStudy(TenantOwnedModel):
    """One procedure on one patient, from the request to the signed report."""

    number = models.CharField(_("number"), max_length=30, blank=True)
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="imaging_studies")
    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="imaging_studies")
    procedure = models.ForeignKey(ImagingProcedure, on_delete=models.PROTECT, related_name="studies")
    doctor = models.ForeignKey(
        "staff.Doctor", on_delete=models.SET_NULL, null=True, blank=True, related_name="imaging_studies"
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
        related_name="imaging_studies",
    )
    urgency = models.CharField(_("urgency"), max_length=10, choices=Urgency.choices, default=Urgency.ROUTINE)
    status = models.CharField(
        _("status"), max_length=12, choices=StudyStatus.choices, default=StudyStatus.ORDERED
    )
    clinical_note = models.TextField(
        _("clinical note"), blank=True, help_text=_("The question the picture has to answer.")
    )
    #: Copied from the price list on the day it was asked for.
    price = models.DecimalField(_("price"), max_digits=12, decimal_places=2, default=Decimal("0"))

    ordered_at = models.DateTimeField(_("ordered"), default=timezone.now)
    ordered_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    machine = models.ForeignKey(
        Machine, on_delete=models.SET_NULL, null=True, blank=True, related_name="studies"
    )
    scheduled_for = models.DateTimeField(_("booked for"), null=True, blank=True)

    started_at = models.DateTimeField(_("started"), null=True, blank=True)
    performed_at = models.DateTimeField(_("pictures taken"), null=True, blank=True)
    performed_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    pregnancy_check = models.CharField(
        _("pregnancy"), max_length=15, choices=PregnancyCheck.choices, blank=True, default=""
    )
    #: Why it went ahead anyway. Only filled when the answer was not a plain "no".
    safety_note = models.CharField(_("safety note"), max_length=250, blank=True)
    contrast_given = models.CharField(
        _("contrast given"), max_length=120, blank=True, help_text=_("Agent and volume.")
    )
    technician_note = models.TextField(_("technician's note"), blank=True)

    due_at = models.DateTimeField(_("report due"), null=True, blank=True)
    reported_at = models.DateTimeField(_("reported"), null=True, blank=True)
    cancelled_reason = models.CharField(_("why it was cancelled"), max_length=200, blank=True)

    verify_token = models.CharField(_("verification token"), max_length=32, blank=True, db_index=True)

    objects = TenantManager.from_queryset(StudyQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-ordered_at"]
        verbose_name = _("imaging study")
        verbose_name_plural = _("imaging studies")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "number"],
                condition=models.Q(number__gt=""),
                name="uniq_imagingstudy_number_per_tenant",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "status", "-ordered_at"]),
            models.Index(fields=["tenant", "patient", "-ordered_at"]),
            models.Index(fields=["tenant", "machine", "scheduled_for"]),
        ]
        # Reading a film is the radiologist's act. A technician changes a study all
        # day long -- starts it, finishes it, attaches pictures -- and must still not
        # be able to say what the picture shows.
        permissions = [("report_imagingstudy", "Can write and sign imaging reports")]

    def __str__(self):
        return self.number or f"Study {self.pk}"

    def get_absolute_url(self):
        return reverse("radiology:detail", kwargs={"pk": self.pk})

    @property
    def is_waiting(self):
        return self.status in WAITING_STATUSES

    @property
    def is_reported(self):
        return self.status == StudyStatus.REPORTED

    @property
    def is_overdue(self):
        return bool(self.status in TO_REPORT_STATUSES and self.due_at and self.due_at < timezone.now())

    @property
    def ends_at(self):
        """When the machine is free again."""
        if not self.scheduled_for:
            return None
        return self.scheduled_for + timedelta(minutes=self.procedure.duration_minutes)

    @property
    def status_class(self):
        return {
            StudyStatus.ORDERED: "badge-muted",
            StudyStatus.SCHEDULED: "badge-info",
            StudyStatus.IN_PROGRESS: "badge-info",
            StudyStatus.PERFORMED: "badge-warning",
            StudyStatus.DRAFTED: "badge-warning",
            StudyStatus.REPORTED: "badge-success",
            StudyStatus.CANCELLED: "badge-danger",
        }.get(self.status, "badge-muted")

    @property
    def referrer(self):
        return self.doctor.display_name if self.doctor_id else self.referred_by

    @property
    def needs_pregnancy_check(self):
        """Radiation, and a patient for whom the question is a real one.

        Twelve to fifty-five, and anybody female whose age nobody recorded: leaving
        out the unknown ages would skip exactly the patients nobody has asked yet.
        """
        if not self.procedure.modality.uses_radiation or self.patient.gender != "female":
            return False
        age = self.patient.age_years
        return age is None or 12 <= age <= 55

    @property
    def has_critical(self):
        report = getattr(self, "report", None)
        return bool(report and report.is_critical)


class ImagingReport(TenantOwnedModel):
    """What the radiologist saw. Frozen once signed.

    A signed report is never edited. A correction is an `Addendum` printed beneath it,
    which is the convention in radiology for the plain reason that somebody may have
    operated on the strength of the first version.
    """

    study = models.OneToOneField(ImagingStudy, on_delete=models.CASCADE, related_name="report")
    technique = models.TextField(_("technique"), blank=True)
    comparison = models.CharField(
        _("compared with"), max_length=200, blank=True, help_text=_("The earlier film, if there was one.")
    )
    findings = models.TextField(_("findings"), blank=True)
    impression = models.TextField(_("impression"), blank=True)

    is_critical = models.BooleanField(
        _("needs telling now"),
        default=False,
        help_text=_("Something the referring doctor has to hear about today, not read tomorrow."),
    )
    critical_told_to = models.CharField(_("who was told"), max_length=160, blank=True)
    critical_told_at = models.DateTimeField(_("told at"), null=True, blank=True)

    signed_at = models.DateTimeField(_("signed"), null=True, blank=True)
    signed_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: Copied at signing, so a report from 2026 keeps the name and degrees it had then.
    signer_name = models.CharField(_("signed by"), max_length=160, blank=True)
    signer_qualifications = models.CharField(_("qualifications"), max_length=200, blank=True)
    signer_registration = models.CharField(_("registration"), max_length=40, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-pk"]
        verbose_name = _("imaging report")
        verbose_name_plural = _("imaging reports")

    def __str__(self):
        return f"Report on {self.study}"

    @property
    def is_signed(self):
        return self.signed_at is not None


class ReportAddendum(TenantOwnedModel):
    """Something added to a signed report. The report above it stays as it was."""

    report = models.ForeignKey(ImagingReport, on_delete=models.CASCADE, related_name="addenda")
    text = models.TextField(_("addendum"))
    written_at = models.DateTimeField(_("written"), default=timezone.now)
    written_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    writer_name = models.CharField(_("written by"), max_length=160, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["written_at", "pk"]
        verbose_name = _("addendum")
        verbose_name_plural = _("addenda")

    def __str__(self):
        return self.text[:60]


class FileKind(models.TextChoices):
    IMAGE = "image", _("Picture")
    DICOM = "dicom", _("DICOM")
    DOCUMENT = "document", _("Document")


class ImagingFile(TenantOwnedModel):
    """A picture, a DICOM file or a scanned strip belonging to a study.

    DICOM files are kept and handed back byte for byte; they are not drawn in the
    browser. A diagnostic viewer is a regulated piece of software, and a thumbnail
    somebody could mistake for one is worse than none.
    """

    study = models.ForeignKey(ImagingStudy, on_delete=models.CASCADE, related_name="files")
    file = models.FileField(
        _("file"), upload_to=tenant_upload_to("imaging"), validators=[uploads.check_document]
    )
    original_name = models.CharField(_("file name"), max_length=200, blank=True)
    kind = models.CharField(_("kind"), max_length=10, choices=FileKind.choices, default=FileKind.IMAGE)
    note = models.CharField(_("note"), max_length=200, blank=True)
    size = models.PositiveBigIntegerField(_("size"), default=0)
    uploaded_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("imaging file")
        verbose_name_plural = _("imaging files")

    def __str__(self):
        return self.original_name or f"File {self.pk}"

    @property
    def is_viewable(self):
        """Can a browser draw it on the page? TIFF and DICOM have to be opened elsewhere."""
        return self.kind == FileKind.IMAGE and not self.file.name.endswith(".tif")
