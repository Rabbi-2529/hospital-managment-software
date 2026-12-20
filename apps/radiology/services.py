"""The imaging workflow: ask, book, take, read, sign.

The same shape as the laboratory's, for the same reason. The steps are enforced here
rather than by whichever button a screen happens to show, because a picture taken of a
pregnant patient nobody asked, or a finding read by a surgeon before a radiologist
signed it, is not something a hidden button prevents.
"""

import secrets
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.events import announce
from apps.core.tenancy import tenant_context
from apps.core.uploads import MAX_FILE_BYTES, identify
from apps.masters.models import DocumentSeries

from .models import (
    WAITING_STATUSES,
    ImagingFile,
    ImagingProcedure,
    ImagingReport,
    ImagingStudy,
    Machine,
    Modality,
    PregnancyCheck,
    ReportAddendum,
    ReportTemplate,
    StudyStatus,
    Urgency,
)


class RadiologyError(ValidationError):
    """A refusal somebody in the department can act on."""


# --------------------------------------------------------------- the request


@transaction.atomic
def request_studies(
    *,
    tenant,
    patient,
    branch,
    procedures,
    doctor=None,
    consultation=None,
    actor=None,
    urgency=Urgency.ROUTINE,
    clinical_note="",
    referred_by="",
):
    """Ask for one study per procedure. Prices are copied now, as a lab order's are."""
    unique = {p.pk: p for p in procedures}
    if not unique:
        raise RadiologyError(_("Choose at least one procedure."))

    made = []
    with tenant_context(tenant):
        for procedure in unique.values():
            made.append(
                ImagingStudy.objects.create(
                    tenant=tenant,
                    number=DocumentSeries.take("radiology_order", tenant=tenant, branch=branch),
                    patient=patient,
                    branch=branch,
                    procedure=procedure,
                    doctor=doctor,
                    consultation=consultation,
                    urgency=urgency,
                    clinical_note=clinical_note,
                    referred_by=referred_by,
                    price=_price_for(procedure, branch),
                    ordered_by=actor,
                    verify_token=secrets.token_urlsafe(16)[:32],
                )
            )
    return made


def _price_for(procedure, branch):
    if procedure.service_id is None:
        return Decimal("0")
    return procedure.service.price_for(branch)


@transaction.atomic
def studies_from_investigations(consultation, investigations, *, actor=None):
    """Send the imaging lines of a note to the department.

    Each line keeps its own urgency: an urgent CT must not drag a routine follow-up
    film to the front of the queue with it.
    """
    wanted = [i for i in investigations if i.imaging_procedure_id and i.imaging_study_id is None]
    if not wanted:
        raise RadiologyError(_("None of those are studies the imaging department offers."))

    made = []
    for investigation in wanted:
        study = request_studies(
            tenant=consultation.tenant,
            patient=consultation.patient,
            branch=consultation.branch,
            procedures=[investigation.imaging_procedure],
            doctor=consultation.doctor,
            consultation=consultation,
            actor=actor,
            urgency=investigation.urgency or Urgency.ROUTINE,
            clinical_note=consultation.summary_line or consultation.chief_complaint[:400],
        )[0]
        investigation.imaging_study = study
        investigation.status = "sent"
        investigation.save(update_fields=["imaging_study", "status", "updated_at"])
        made.append(study)
    return made


# ------------------------------------------------------------------- booking


def _lock(study):
    """This study, read again under a lock. Two technicians pressing Start is normal."""
    return (
        ImagingStudy.objects.select_for_update(of=("self",))
        .select_related("procedure__modality", "patient", "branch")
        .get(pk=study.pk)
    )


@transaction.atomic
def schedule(study, *, when, machine=None, actor=None):
    """Book a time, and the machine if one is named.

    A named machine cannot hold two patients at once. The machine row is locked
    first, because two receptionists both finding it free is how that happens.
    """
    with tenant_context(study.tenant):
        study = _lock(study)
        if not study.is_waiting:
            raise RadiologyError(_("That study has already been started or cancelled."))
        if when < timezone.now() - timedelta(minutes=5):
            raise RadiologyError(_("That time has already passed."))

        if machine is not None:
            machine = Machine.objects.select_for_update(of=("self",)).get(pk=machine.pk)
            if machine.modality_id != study.procedure.modality_id:
                raise RadiologyError(
                    _("%(machine)s does not do %(modality)s.")
                    % {"machine": machine, "modality": study.procedure.modality}
                )
            if machine.branch_id != study.branch_id:
                raise RadiologyError(_("%(machine)s is at another branch.") % {"machine": machine})
            clash = _clash(machine, when, study)
            if clash:
                raise RadiologyError(
                    _("%(machine)s is taken then by %(number)s, until %(until)s.")
                    % {
                        "machine": machine,
                        "number": clash.number,
                        "until": timezone.localtime(clash.ends_at).strftime("%H:%M"),
                    }
                )

        study.machine = machine
        study.scheduled_for = when
        study.status = StudyStatus.SCHEDULED
        study.save(update_fields=["machine", "scheduled_for", "status", "updated_at"])
        return study


def _clash(machine, when, study):
    """Whoever has this machine in the window this study needs, or None."""
    until = when + timedelta(minutes=study.procedure.duration_minutes)
    nearby = (
        ImagingStudy.objects.filter(
            machine=machine,
            status__in=(StudyStatus.SCHEDULED, StudyStatus.IN_PROGRESS),
            scheduled_for__lt=until,
            # Nothing runs longer than the longest procedure allowed, so a day's
            # reach backwards is ample and keeps the index useful.
            scheduled_for__gt=when - timedelta(days=1),
        )
        .exclude(pk=study.pk)
        .select_related("procedure")
        .order_by("scheduled_for")
    )
    return next((other for other in nearby if other.ends_at > when), None)


# --------------------------------------------------------------- the pictures


@transaction.atomic
def start(study, *, actor=None, pregnancy_check="", safety_note=""):
    """The patient is on the table.

    For anything that uses radiation on somebody who could be pregnant, the question
    has to have been asked. If the answer is not a plain no, going ahead needs a
    reason in writing -- it is sometimes right, and never by default.
    """
    with tenant_context(study.tenant):
        study = _lock(study)
        if not study.is_waiting:
            raise RadiologyError(_("That study has already been started or cancelled."))

        if study.needs_pregnancy_check:
            if pregnancy_check not in PregnancyCheck.values or not pregnancy_check:
                raise RadiologyError(_("Ask about pregnancy before starting, and record the answer."))
            if (
                pregnancy_check in (PregnancyCheck.POSSIBLE, PregnancyCheck.PREGNANT)
                and not safety_note.strip()
            ):
                raise RadiologyError(
                    _("She may be pregnant. Write down who decided to go ahead, and why, before starting.")
                )
            study.pregnancy_check = pregnancy_check
        elif study.procedure.modality.uses_radiation:
            study.pregnancy_check = PregnancyCheck.NOT_APPLICABLE

        study.safety_note = safety_note.strip()[:250]
        study.started_at = timezone.now()
        study.status = StudyStatus.IN_PROGRESS
        study.save(update_fields=["pregnancy_check", "safety_note", "started_at", "status", "updated_at"])
        return study


@transaction.atomic
def complete(study, *, actor=None, contrast_given="", technician_note=""):
    """Pictures taken. The clock on the report starts now, not when it was ordered."""
    with tenant_context(study.tenant):
        study = _lock(study)
        if study.status != StudyStatus.IN_PROGRESS:
            raise RadiologyError(_("Start the study before finishing it."))
        if study.procedure.uses_contrast and not contrast_given.strip():
            raise RadiologyError(
                _("This procedure uses contrast. Record what was given, or write that none was.")
            )
        study.performed_at = timezone.now()
        study.performed_by = actor
        study.contrast_given = contrast_given.strip()[:120]
        study.technician_note = technician_note.strip()
        study.status = StudyStatus.PERFORMED
        study.due_at = study.performed_at + timedelta(hours=_report_hours(study))
        study.save(
            update_fields=[
                "performed_at",
                "performed_by",
                "contrast_given",
                "technician_note",
                "status",
                "due_at",
                "updated_at",
            ]
        )
        return study


def _report_hours(study):
    hours = study.procedure.turnaround_hours
    if study.urgency == Urgency.STAT:
        return min(hours, 1)
    if study.urgency == Urgency.URGENT:
        return min(hours, 4)
    return hours


@transaction.atomic
def cancel(study, *, reason, actor=None):
    """Only before the pictures exist. After that the study happened, whoever regrets it."""
    if not (reason or "").strip():
        raise RadiologyError(_("Say why it is being cancelled."))
    with tenant_context(study.tenant):
        study = _lock(study)
        if study.status not in (*WAITING_STATUSES, StudyStatus.IN_PROGRESS):
            raise RadiologyError(_("The pictures have been taken. It can no longer be cancelled."))
        study.status = StudyStatus.CANCELLED
        study.cancelled_reason = reason.strip()[:200]
        study.save(update_fields=["status", "cancelled_reason", "updated_at"])
        # Not silently: the doctor who asked sees the line go back to "cancelled".
        study.investigations.update(status="cancelled")
        return study


# ------------------------------------------------------------------- the files


@transaction.atomic
def attach(study, uploads, *, actor=None, note=""):
    """Add pictures to a study. All of them or none, so a refusal is easy to act on."""
    uploads = list(uploads)
    if not uploads:
        raise RadiologyError(_("Choose a file first."))
    if study.status == StudyStatus.CANCELLED:
        raise RadiologyError(_("That study was cancelled."))

    checked = []
    for upload in uploads:
        if upload.size > MAX_FILE_BYTES:
            raise RadiologyError(_("%(name)s is larger than 200 MB.") % {"name": upload.name})
        checked.append((upload, *identify(upload)))

    made = []
    with tenant_context(study.tenant):
        for upload, kind, extension in checked:
            original = upload.name
            # Stored under the extension its contents earned, not the one it came with.
            upload.name = f"{original.rsplit('.', 1)[0]}{extension}"
            made.append(
                ImagingFile.objects.create(
                    tenant=study.tenant,
                    study=study,
                    file=upload,
                    original_name=original[:200],
                    kind=kind,
                    note=note.strip()[:200],
                    size=upload.size,
                    uploaded_by=actor,
                )
            )
    return made


# ------------------------------------------------------------------ the report


def _report_of(study):
    return ImagingReport.objects.filter(study=study).first() or ImagingReport(
        tenant=study.tenant, study=study
    )


@transaction.atomic
def save_report(
    study, *, technique="", comparison="", findings="", impression="", is_critical=False, actor=None
):
    """Keep the draft. Nobody outside the reporting room can read it yet."""
    with tenant_context(study.tenant):
        study = _lock(study)
        if study.is_reported:
            raise RadiologyError(_("That report is signed. Add an addendum instead."))
        if study.status not in (StudyStatus.PERFORMED, StudyStatus.DRAFTED):
            raise RadiologyError(_("There are no pictures to report yet."))

        report = _report_of(study)
        report.technique = technique.strip()
        report.comparison = comparison.strip()[:200]
        report.findings = findings.strip()
        report.impression = impression.strip()
        report.is_critical = bool(is_critical)
        report.save()
        if study.status != StudyStatus.DRAFTED:
            study.status = StudyStatus.DRAFTED
            study.save(update_fields=["status", "updated_at"])
        return report


@transaction.atomic
def sign_report(study, *, actor=None):
    """Make it real. From here it can be read, printed and acted on."""
    with tenant_context(study.tenant):
        study = _lock(study)
        report = _report_of(study)
        if study.is_reported:
            raise RadiologyError(_("That report is already signed."))
        if report.pk is None or study.status != StudyStatus.DRAFTED:
            raise RadiologyError(_("Write the report before signing it."))
        if not report.impression:
            raise RadiologyError(_("A report needs an impression. It is the part everybody reads."))

        report.signed_at = timezone.now()
        report.signed_by = actor
        _copy_signer(report, actor)
        report.save()
        study.status = StudyStatus.REPORTED
        study.reported_at = report.signed_at
        study.save(update_fields=["status", "reported_at", "updated_at"])
        study.investigations.update(status="done")
        announce("imaging_reported", study, critical=report.is_critical)
        return report


def _copy_signer(report, actor):
    if actor is None:
        return
    doctor = getattr(actor, "doctor", None)
    report.signer_name = doctor.display_name if doctor else actor.full_name
    report.signer_qualifications = doctor.qualifications if doctor else ""
    report.signer_registration = doctor.registration_no if doctor else ""


def add_addendum(study, *, text, actor=None):
    """Say something more, or something different, underneath what was signed."""
    if not (text or "").strip():
        raise RadiologyError(_("The addendum is empty."))
    if not study.is_reported:
        raise RadiologyError(_("That report is not signed yet, so it can simply be edited."))
    doctor = getattr(actor, "doctor", None) if actor else None
    with tenant_context(study.tenant):
        return ReportAddendum.objects.create(
            tenant=study.tenant,
            report=study.report,
            text=text.strip(),
            written_by=actor,
            writer_name=doctor.display_name if doctor else (actor.full_name if actor else ""),
        )


def record_critical_call(study, *, told_to, actor=None):
    """Write down that a human being was told, and who."""
    if not (told_to or "").strip():
        raise RadiologyError(_("Write down who was told."))
    with tenant_context(study.tenant):
        report = ImagingReport.objects.filter(study=study).first()
        if report is None or not report.is_critical:
            raise RadiologyError(_("That report is not marked as needing an urgent call."))
        report.critical_told_to = told_to.strip()[:160]
        report.critical_told_at = timezone.now()
        report.save(update_fields=["critical_told_to", "critical_told_at", "updated_at"])
        return report


def templates_for(procedure):
    """Templates for this procedure first, then the general ones for its modality."""
    rows = ReportTemplate.objects.active().filter(modality_id=procedure.modality_id)
    return sorted(
        (t for t in rows if t.procedure_id in (None, procedure.pk)),
        key=lambda t: (t.procedure_id is None, t.name),
    )


# ------------------------------------------------------------------ the starter lists

DEFAULT_MODALITIES = [
    # (name, code, uses radiation)
    ("X-ray", "XR", True),
    ("Ultrasonogram", "US", False),
    ("CT scan", "CT", True),
    ("MRI", "MR", False),
    ("ECG", "ECG", False),
]

DEFAULT_PROCEDURES = [
    # (modality, name, code, body part, contrast, minutes, report hours, preparation)
    ("XR", "X-ray chest P/A view", "XR-CHEST-PA", "Chest", False, 10, 6, ""),
    ("XR", "X-ray abdomen erect", "XR-ABD", "Abdomen", False, 10, 6, ""),
    ("XR", "X-ray lumbosacral spine B/V", "XR-LS", "Spine", False, 15, 12, ""),
    ("XR", "X-ray knee B/V", "XR-KNEE", "Knee", False, 10, 12, ""),
    ("US", "USG whole abdomen", "US-WA", "Abdomen", False, 20, 4, "Fasting 6 hours, full bladder."),
    ("US", "USG pregnancy profile", "US-PREG", "Pelvis", False, 20, 4, "Full bladder in early pregnancy."),
    ("US", "USG KUB region", "US-KUB", "Abdomen", False, 15, 4, "Full bladder."),
    ("CT", "CT brain, plain", "CT-BRAIN", "Head", False, 15, 12, ""),
    (
        "CT",
        "CT abdomen with contrast",
        "CT-ABD-C",
        "Abdomen",
        True,
        30,
        24,
        "Fasting 4 hours. Bring a recent creatinine.",
    ),
    ("CT", "HRCT chest", "CT-HRCT", "Chest", False, 15, 24, ""),
    ("MR", "MRI brain", "MR-BRAIN", "Head", False, 40, 24, "No metal. Tell us about any implant."),
    ("MR", "MRI lumbosacral spine", "MR-LS", "Spine", False, 40, 24, "No metal. Tell us about any implant."),
    ("ECG", "ECG, 12 lead", "ECG-12", "Heart", False, 10, 2, ""),
]

DEFAULT_TEMPLATES = [
    # (name, modality, procedure code, technique, findings, impression)
    (
        "Normal chest X-ray",
        "XR",
        "XR-CHEST-PA",
        "P/A view of the chest, erect.",
        "Both lung fields are clear.\nThe heart is normal in transverse diameter.\n"
        "Both domes of the diaphragm are normal in position and contour.\n"
        "The costophrenic angles are clear.\nThe bony thorax shows no abnormality.",
        "Normal chest radiograph.",
    ),
    (
        "Normal USG whole abdomen",
        "US",
        "US-WA",
        "Real-time ultrasonography of the whole abdomen.",
        "Liver: normal in size with uniform echotexture. No focal lesion.\n"
        "Gall bladder: normal, no calculus.\nCommon bile duct: not dilated.\n"
        "Pancreas and spleen: normal.\n"
        "Kidneys: normal in size and position, no calculus or hydronephrosis.\n"
        "Urinary bladder: well filled, wall smooth.\nNo ascites.",
        "Normal study of the whole abdomen.",
    ),
    (
        "Normal CT brain",
        "CT",
        "CT-BRAIN",
        "Axial sections from the skull base to the vertex, without contrast.",
        "No intracranial haemorrhage, infarct or mass is seen.\n"
        "The ventricles and cisterns are normal.\nThere is no midline shift.\n"
        "The visible bones are intact.",
        "Normal plain CT of the brain.",
    ),
    (
        "Normal ECG",
        "ECG",
        "ECG-12",
        "",
        "Rate:   /min, regular.\nAxis normal.\nPR, QRS and QT intervals within normal limits.\n"
        "No ST-T change.",
        "Normal sinus rhythm. Normal ECG.",
    ),
]


def ensure_default_imaging(tenant):
    """The modalities, the everyday procedures and a few normal reports.

    Only ever adds, and only to an empty list: a hospital that has trimmed its
    catalogue must not find MRI back in it after the next deployment. Procedures come
    without a price, because a made-up one is a bill somebody will argue with.
    """
    with tenant_context(tenant), transaction.atomic():
        if Modality.objects.exists():
            return False
        modalities = {
            code: Modality.objects.create(
                tenant=tenant, name=name, code=code, uses_radiation=radiation, position=position
            )
            for position, (name, code, radiation) in enumerate(DEFAULT_MODALITIES)
        }
        procedures = {
            code: ImagingProcedure.objects.create(
                tenant=tenant,
                modality=modalities[modality],
                name=name,
                code=code,
                body_part=part,
                uses_contrast=contrast,
                duration_minutes=minutes,
                turnaround_hours=hours,
                preparation=preparation,
            )
            for modality, name, code, part, contrast, minutes, hours, preparation in DEFAULT_PROCEDURES
        }
        for name, modality, procedure, technique, findings, impression in DEFAULT_TEMPLATES:
            ReportTemplate.objects.create(
                tenant=tenant,
                name=name,
                modality=modalities[modality],
                procedure=procedures[procedure],
                technique=technique,
                findings=findings,
                impression=impression,
            )
        return True
