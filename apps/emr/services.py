"""What the consultation screen is allowed to do, and in what order.

The rules live here rather than in the views because three screens drive the same
moves -- the doctor's own console, the appointment detail page and the patient
record -- and three copies of "may this be signed?" would be three chances to
disagree.
"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.appointments import services as appointment_services
from apps.appointments.models import AppointmentSource, AppointmentStatus, VisitKind
from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries

from .models import (
    Certificate,
    CertificateKind,
    Consultation,
    ConsultationDiagnosis,
    ConsultationStatus,
    FavouriteMedicine,
    Investigation,
    Prescription,
    PrescriptionItem,
    Vitals,
)


class ConsultationError(ValidationError):
    """A refusal a clinician can act on."""


def start_consultation(*, tenant, patient, doctor, branch, actor=None, appointment=None, **extra):
    """Open the note for a visit, or hand back the one already open.

    Idempotent on purpose. A doctor who clicks "start" twice, or whose connection
    drops mid-consultation, must land back in the same note rather than start a
    second one -- two half-written notes for one visit is worse than either.
    """
    with tenant_context(tenant):
        if appointment is not None:
            existing = Consultation.objects.filter(appointment=appointment).first()
            if existing is not None:
                return existing
            if appointment.patient_id != patient.pk:
                raise ConsultationError(_("That appointment is for a different patient."))
        else:
            # A walk-in has no appointment to match on, so the open draft for this
            # patient with this doctor today is the same visit. Without this, a
            # double-clicked "start" leaves two half-written notes for one visit,
            # and the doctor has no way to know which one they are looking at.
            open_today = (
                Consultation.objects.filter(
                    patient=patient,
                    doctor=doctor,
                    status=ConsultationStatus.DRAFT,
                    seen_at__date=timezone.localdate(),
                    appointment__isnull=True,
                )
                .order_by("-seen_at")
                .first()
            )
            if open_today is not None:
                return open_today

        consultation = Consultation(
            tenant=tenant,
            patient=patient,
            doctor=doctor,
            branch=branch,
            appointment=appointment,
            department=extra.pop("department", None) or getattr(doctor, "department", None),
            kind=extra.pop("kind", None) or "opd",
            seen_at=timezone.now(),
            **extra,
        )
        consultation.number = DocumentSeries.take("consultation", tenant=tenant, branch=branch)
        consultation.save()

        # The appointment and the note are one event seen from two sides: opening
        # the note is the moment the patient is with the doctor. If reception never
        # checked them in -- a doctor who takes the next patient themselves, a quiet
        # morning with nobody on the desk -- catch the appointment up rather than
        # leave it reading "booked" for a visit that has already happened.
        if appointment is not None and not appointment.is_closed:
            if appointment.status == AppointmentStatus.BOOKED:
                appointment_services.check_in(appointment, actor=actor)
                appointment.refresh_from_db()
            if appointment.status in (
                AppointmentStatus.CHECKED_IN,
                AppointmentStatus.CALLED,
            ):
                appointment_services.start_consultation(appointment, actor=actor)
        return consultation


def record_vitals(*, consultation=None, patient=None, tenant=None, actor=None, **readings):
    """Store one set of readings. Separate row, own timestamp -- see the model."""
    patient = patient or (consultation.patient if consultation else None)
    tenant = tenant or (consultation.tenant if consultation else None)
    if patient is None or tenant is None:
        raise ConsultationError(_("Vitals need a patient."))

    with tenant_context(tenant):
        vitals = Vitals(
            tenant=tenant,
            patient=patient,
            consultation=consultation,
            taken_by=actor,
            **readings,
        )
        vitals.full_clean(exclude=["tenant"])
        vitals.save()
        return vitals


def set_diagnoses(consultation, entries, *, actor=None):
    """Replace the consultation's diagnoses with `entries`.

    Replace rather than merge, because the screen hands over the whole list every
    time and a merge would make removing a diagnosis impossible. `entries` is a list
    of dicts: {coded, text, certainty, is_primary, note}.
    """
    _require_editable(consultation)
    with tenant_context(consultation.tenant), transaction.atomic():
        consultation.diagnoses.all().delete()
        made = []
        seen_primary = False
        for entry in entries:
            if not entry.get("coded") and not (entry.get("text") or "").strip():
                continue
            is_primary = bool(entry.get("is_primary")) and not seen_primary
            seen_primary = seen_primary or is_primary
            made.append(
                ConsultationDiagnosis(
                    tenant=consultation.tenant,
                    consultation=consultation,
                    coded=entry.get("coded"),
                    text=(entry.get("text") or "").strip(),
                    certainty=entry.get("certainty") or "provisional",
                    is_primary=is_primary,
                    note=(entry.get("note") or "")[:200],
                )
            )
        # Exactly one primary, and if the doctor marked none, the first is it.
        if made and not seen_primary:
            made[0].is_primary = True
        ConsultationDiagnosis.objects.bulk_create(made)
        return made


def save_prescription(consultation, lines, *, actor=None, note=""):
    """Write or rewrite the prescription for this consultation.

    Each line is a dict: {medicine, written_as, generic_name, dose, frequency,
    duration, route, instructions, quantity}. The medicine's own name and generic
    are copied onto the line here, which is the point at which the prescription
    stops depending on the catalogue.
    """
    _require_editable(consultation)
    tenant = consultation.tenant
    with tenant_context(tenant), transaction.atomic():
        prescription = getattr(consultation, "prescription", None)
        if prescription is None:
            prescription = Prescription.objects.create(
                tenant=tenant,
                consultation=consultation,
                patient=consultation.patient,
                doctor=consultation.doctor,
                number=DocumentSeries.take("prescription", tenant=tenant, branch=consultation.branch),
            )
        prescription.note = note
        prescription.save(update_fields=["note", "updated_at"])
        # Saving a draft five times is still one prescription.
        already = set(prescription.items.values_list("medicine_id", flat=True))
        prescription.items.all().delete()

        made = []
        for position, line in enumerate(lines):
            medicine = line.get("medicine")
            written_as = (line.get("written_as") or "").strip()
            if medicine is not None and not written_as:
                written_as = medicine.label
            if not written_as:
                continue
            made.append(
                PrescriptionItem(
                    tenant=tenant,
                    prescription=prescription,
                    medicine=medicine,
                    written_as=written_as[:200],
                    generic_name=(line.get("generic_name") or getattr(medicine, "generic_name", ""))[:160],
                    dose=(line.get("dose") or "")[:60],
                    frequency=(line.get("frequency") or "")[:40],
                    duration=(line.get("duration") or "")[:40],
                    route=line.get("route") or "oral",
                    instructions=(line.get("instructions") or "")[:200],
                    quantity=line.get("quantity") or None,
                    position=position,
                )
            )
        PrescriptionItem.objects.bulk_create(made)
        _remember_favourites(consultation.doctor, [item for item in made if item.medicine_id not in already])
        return prescription


def _remember_favourites(doctor, items):
    """Count what this doctor prescribes, so the picker can offer it first.

    A count rather than a starred list: a list has to be curated, a count curates
    itself.
    """
    for item in items:
        if item.medicine_id is None:
            continue
        favourite, _created = FavouriteMedicine.objects.get_or_create(
            tenant=item.tenant, doctor=doctor, medicine_id=item.medicine_id
        )
        favourite.times_used += 1
        favourite.last_used_at = timezone.now()
        if item.dose:
            favourite.dose = item.dose
        if item.frequency:
            favourite.frequency = item.frequency
        if item.duration:
            favourite.duration = item.duration
        if item.instructions:
            favourite.instructions = item.instructions
        favourite.save()


def set_investigations(consultation, entries, *, actor=None):
    """Replace what was asked for. Entries already sent to a department are left alone.

    A doctor editing their note must not be able to un-order a test the lab has
    already taken a sample for; that request exists in the world now.
    """
    _require_editable(consultation)
    with tenant_context(consultation.tenant), transaction.atomic():
        consultation.investigations.filter(lab_order__isnull=True, imaging_study__isnull=True).delete()
        made = [
            Investigation(
                tenant=consultation.tenant,
                consultation=consultation,
                text=(entry.get("text") or "").strip()[:200],
                lab_test=entry.get("lab_test"),
                imaging_procedure=entry.get("imaging_procedure"),
                urgency=entry.get("urgency") or "routine",
                note=(entry.get("note") or "")[:200],
            )
            for entry in entries
            if (entry.get("text") or "").strip() or entry.get("lab_test") or entry.get("imaging_procedure")
        ]
        for investigation in made:
            if not investigation.text:
                investigation.text = str(investigation.lab_test or investigation.imaging_procedure)[:200]
        Investigation.objects.bulk_create(made)
        return made


def sign(consultation, *, actor=None):
    """Close the note. After this it can be amended but not quietly rewritten."""
    if consultation.status != ConsultationStatus.DRAFT:
        raise ConsultationError(_("That note is already signed."))
    if not _has_anything(consultation):
        raise ConsultationError(_("There is nothing in this note yet. Write something before signing it."))

    with tenant_context(consultation.tenant), transaction.atomic():
        # A note that has been amended once says so for good. Signing it again as
        # plainly "signed" would erase the fact that it changed after somebody may
        # have acted on the first version, which is the one thing the amendment
        # trail exists to preserve.
        consultation.status = (
            ConsultationStatus.AMENDED if consultation.amendment_reason else ConsultationStatus.SIGNED
        )
        consultation.signed_at = timezone.now()
        consultation.signed_by = actor
        consultation.save(update_fields=["status", "signed_at", "signed_by", "updated_at"])

        appointment = consultation.appointment
        if appointment is not None and appointment.status == AppointmentStatus.IN_CONSULTATION:
            appointment_services.complete(appointment, actor=actor)

        if consultation.follow_up_on:
            _book_follow_up(consultation, actor=actor)
        return consultation


def _book_follow_up(consultation, *, actor=None):
    """Try to book the return visit the doctor wrote down.

    Deliberately forgiving: if the clinic that day is full or the doctor is away,
    the date stays on the note as an intention and the front desk sorts it out.
    A consultation must never fail to sign because a slot was taken.
    """
    from apps.appointments.slots import next_free_slots

    try:
        candidates = next_free_slots(
            consultation.doctor,
            consultation.branch,
            since=consultation.follow_up_on,
            days=14,
            limit=1,
        )
        if not candidates:
            return None
        appointment = consultation.appointment
        if appointment is not None:
            return appointment_services.book_followup(
                appointment,
                start_at=candidates[0].start,
                actor=actor,
                reason=consultation.follow_up_note or "",
            )
        # A walk-in has no appointment to follow, but the doctor still wrote a date
        # down. Booking it anyway is the whole point: the patient was told to come
        # back, and how they arrived the first time has nothing to do with it.
        return appointment_services.book(
            tenant=consultation.tenant,
            patient=consultation.patient,
            doctor=consultation.doctor,
            branch=consultation.branch,
            start_at=candidates[0].start,
            actor=actor,
            source=AppointmentSource.FOLLOWUP,
            visit_kind=VisitKind.FOLLOWUP,
            reason=consultation.follow_up_note or "",
        )
    except (ValidationError, appointment_services.BookingError):
        return None


def amend(consultation, *, reason, actor=None):
    """Reopen a signed note, with the reason recorded on it."""
    if consultation.status == ConsultationStatus.DRAFT:
        raise ConsultationError(_("That note has not been signed yet."))
    if not (reason or "").strip():
        raise ConsultationError(_("Say why the note is being amended."))

    with tenant_context(consultation.tenant):
        stamp = timezone.localtime().strftime("%d %b %Y %H:%M")
        who = getattr(actor, "full_name", "") or _("a user")
        entry = f"[{stamp}] {who}: {reason.strip()}"
        consultation.amendment_reason = (
            f"{consultation.amendment_reason}\n{entry}".strip() if consultation.amendment_reason else entry
        )
        consultation.status = ConsultationStatus.DRAFT
        consultation.save(update_fields=["status", "amendment_reason", "updated_at"])
        return consultation


def issue_certificate(*, consultation=None, patient=None, doctor=None, tenant=None, actor=None, **fields):
    """Write a certificate, copying the doctor's details onto it.

    Copied because the letter is a document somebody walks out holding: what it says
    must not change when the doctor's qualifications line is edited next year.
    """
    patient = patient or (consultation.patient if consultation else None)
    doctor = doctor or (consultation.doctor if consultation else None)
    tenant = tenant or (consultation.tenant if consultation else None)
    if not (patient and doctor and tenant):
        raise ConsultationError(_("A certificate needs a patient and a doctor."))

    with tenant_context(tenant):
        certificate = Certificate(
            tenant=tenant,
            consultation=consultation,
            patient=patient,
            doctor=doctor,
            doctor_name=doctor.display_name,
            doctor_qualifications=doctor.qualifications,
            doctor_registration=doctor.registration_no,
            **fields,
        )
        certificate.number = DocumentSeries.take(
            "certificate",
            tenant=tenant,
            branch=consultation.branch if consultation else None,
        )
        if not certificate.body:
            certificate.body = default_certificate_body(certificate)
        certificate.full_clean(exclude=["tenant", "consultation"])
        certificate.save()
        return certificate


def default_certificate_body(certificate):
    """Sensible wording so nobody starts from an empty box."""
    name = certificate.patient.full_name
    if certificate.kind == CertificateKind.SICK_LEAVE and certificate.from_date:
        days = certificate.days or 1
        diagnosis = (
            _(" on account of %(what)s") % {"what": certificate.diagnosis_text}
            if certificate.diagnosis_text
            else ""
        )
        return str(
            _(
                "This is to certify that %(name)s was examined by me and is advised rest "
                "for %(days)s day(s) from %(start)s to %(end)s%(diagnosis)s."
            )
        ) % {
            "name": name,
            "days": days,
            "start": certificate.from_date.strftime("%d %B %Y"),
            "end": (certificate.to_date or certificate.from_date).strftime("%d %B %Y"),
            "diagnosis": diagnosis,
        }
    if certificate.kind == CertificateKind.FITNESS:
        return str(
            _("This is to certify that %(name)s was examined by me and is found fit to " "resume duty.")
        ) % {"name": name}
    return str(_("This is to certify that %(name)s was examined by me.")) % {"name": name}


def apply_template(template, *, doctor=None):
    """Turn a saved template into prescription lines the screen can show."""
    template.times_used += 1
    template.save(update_fields=["times_used", "updated_at"])
    return list(template.lines or [])


def _require_editable(consultation):
    if not consultation.is_editable:
        raise ConsultationError(_("That note is signed. Amend it first, with a reason, if it has to change."))


def _has_anything(consultation):
    """Is there a note here at all, or just an empty form somebody opened?"""
    text_written = any(
        (getattr(consultation, field) or "").strip()
        for field in (
            "chief_complaint",
            "history_present",
            "examination",
            "clinical_note",
            "advice",
            "referral_to",
        )
    )
    if text_written:
        return True
    if consultation.diagnoses.exists() or consultation.investigations.exists():
        return True
    prescription = getattr(consultation, "prescription", None)
    return bool(prescription and prescription.items.exists())
