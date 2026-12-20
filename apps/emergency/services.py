"""Arriving, being triaged, being seen, and leaving."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.emr.services import start_consultation
from apps.ipd.leaving import record_death
from apps.ipd.services import current_admission
from apps.masters.models import DocumentSeries
from apps.patients.models import Patient
from apps.patients.services import register_patient

from .models import (
    Arrival,
    Disposition,
    EmergencyNote,
    EmergencyVisit,
    Level,
    MedicoLegalCase,
    Triage,
)


class EmergencyError(ValidationError):
    """A refusal the department can act on."""


def _lock(visit):
    return (
        EmergencyVisit.objects.select_for_update(of=("self",))
        .select_related("patient", "branch", "doctor__user")
        .get(pk=visit.pk)
    )


def _require_here(visit):
    if not visit.is_here:
        raise EmergencyError(_("They have already left: %(how)s.") % {"how": visit.get_disposition_display()})


@transaction.atomic
def arrive(
    *,
    tenant,
    branch,
    complaint,
    patient=None,
    full_name="",
    gender="",
    age_years=None,
    phone="",
    level=None,
    actor=None,
    **details,
):
    """Put somebody on the board. A name is welcome and not required."""
    complaint = (complaint or "").strip()
    if not complaint:
        raise EmergencyError(_("Write what is wrong, in a few words."))
    with tenant_context(tenant):
        number = None
        if patient is not None:
            if patient.is_deceased:
                raise EmergencyError(_("This patient is recorded as deceased."))
            here = EmergencyVisit.objects.here().filter(patient=patient).first()
            if here is not None:
                raise EmergencyError(_("They are already here, as %(number)s.") % {"number": here.number})
            staying = current_admission(patient)
            if staying is not None:
                raise EmergencyError(_("They are an inpatient, %(number)s.") % {"number": staying.number})
        else:
            if not gender:
                raise EmergencyError(_("Choose male, female or other."))
            number = DocumentSeries.take("emergency_visit", tenant=tenant, branch=branch)
            full_name = (full_name or "").strip()
            about = {}
            if age_years is not None:
                about = {"date_of_birth": Patient.dob_from_age(age_years), "dob_is_estimated": True}
            patient = register_patient(
                tenant=tenant,
                branch=branch,
                actor=actor,
                full_name=full_name or _unknown(gender, number),
                gender=gender,
                phone=(phone or "").strip(),
                is_provisional=True,
                **about,
            )
        visit = EmergencyVisit(
            tenant=tenant,
            branch=branch,
            patient=patient,
            complaint=complaint,
            registered_by=actor,
            **details,
        )
        if visit.arrival != Arrival.AMBULANCE:
            visit.ambulance_no = ""
        visit.full_clean(exclude=["tenant", "number"])
        visit.number = number or DocumentSeries.take("emergency_visit", tenant=tenant, branch=branch)
        visit.save()
        if level:
            triage(visit, level=level, actor=actor)
            visit.refresh_from_db()
        return visit


def _unknown(gender, number):
    """A name nobody else has, so two unknown men cannot be mistaken for each other."""
    who = {"male": _("Unknown man"), "female": _("Unknown woman")}.get(gender, _("Unknown person"))
    return f"{who} {number}"


@transaction.atomic
def triage(visit, *, level, reason="", actor=None):
    """Say how urgent they are. Saying it again keeps the first answer too."""
    if level not in Level.values:
        raise EmergencyError(_("Choose a level from 1 to 5."))
    with tenant_context(visit.tenant):
        visit = _lock(visit)
        _require_here(visit)
        if visit.level is not None and visit.level != level and not (reason or "").strip():
            raise EmergencyError(_("Say what changed."))
        row = Triage.objects.create(
            tenant=visit.tenant,
            visit=visit,
            level=level,
            reason=(reason or "").strip()[:250],
            triaged_by=actor,
        )
        visit.level, visit.triaged_at = level, row.triaged_at
        visit.save(update_fields=["level", "triaged_at", "updated_at"])
        return row


def place(visit, *, place):
    with tenant_context(visit.tenant):
        _require_here(visit)
        visit.place = (place or "").strip()[:40]
        visit.save(update_fields=["place", "updated_at"])


@transaction.atomic
def see(visit, *, doctor, actor=None):
    """A doctor takes them. The first one stops the clock; a later one takes over."""
    if doctor is None:
        raise EmergencyError(_("Choose the doctor."))
    with tenant_context(visit.tenant):
        visit = _lock(visit)
        _require_here(visit)
        if visit.doctor_id != doctor.pk or not visit.seen_at:
            visit.fee = doctor.fee_for("emergency")
        visit.doctor = doctor
        visit.seen_at = visit.seen_at or timezone.now()
        visit.save(update_fields=["doctor", "seen_at", "fee", "updated_at"])
        return visit


@transaction.atomic
def write_consultation(visit, *, doctor, actor=None):
    """Open the clinical note, which is where the prescription and the tests come from."""
    visit = see(visit, doctor=doctor, actor=actor)
    with tenant_context(visit.tenant):
        note = start_consultation(
            tenant=visit.tenant,
            patient=visit.patient,
            doctor=doctor,
            branch=visit.branch,
            kind="emergency",
            chief_complaint=visit.complaint,
            actor=actor,
        )
        visit.consultation = note
        visit.save(update_fields=["consultation", "updated_at"])
        return note


def add_note(visit, *, note, actor=None):
    if not (note or "").strip():
        raise EmergencyError(_("Write something."))
    with tenant_context(visit.tenant):
        _require_here(visit)
        return EmergencyNote.objects.create(
            tenant=visit.tenant, visit=visit, note=note.strip(), written_by=actor
        )


def set_mlc(visit, *, is_mlc, actor=None):
    with tenant_context(visit.tenant):
        if not is_mlc and MedicoLegalCase.objects.filter(visit=visit).exists():
            raise EmergencyError(_("The case is already written. It cannot be un-made."))
        if visit.is_mlc == is_mlc:
            return
        visit.is_mlc = is_mlc
        visit.save(update_fields=["is_mlc", "updated_at"])
        # Somebody may ask later why the police were not told, and who decided that.
        note = _("Marked medico-legal.") if is_mlc else _("Marked not medico-legal.")
        EmergencyNote.objects.create(tenant=visit.tenant, visit=visit, note=note, written_by=actor)


# --------------------------------------------------------------------- leaving


def _require_case(visit):
    """Once the patient has gone, the injuries can no longer be looked at."""
    if visit.is_mlc and not MedicoLegalCase.objects.filter(visit=visit).exists():
        raise EmergencyError(_("This is a medico-legal case. Write the case before they leave."))


def _close(visit, disposition, note, actor):
    visit.disposition = disposition
    visit.left_at = timezone.now()
    visit.left_note = (note or "").strip()[:250]
    visit.closed_by = actor
    visit.save()
    return visit


@transaction.atomic
def leave(visit, *, disposition, note="", actor=None):
    """Home, another hospital, or out of the door. Admission and death have their own."""
    if disposition in (Disposition.ADMITTED, Disposition.DIED, Disposition.BROUGHT_DEAD):
        raise EmergencyError(_("Use the admission form, or record the death."))
    if disposition not in Disposition.values:
        raise EmergencyError(_("Choose how they left."))
    with tenant_context(visit.tenant):
        visit = _lock(visit)
        _require_here(visit)
        if disposition == Disposition.UNSEEN:
            if visit.seen_at:
                raise EmergencyError(_("A doctor has seen them. Say they left against advice."))
        else:
            if not visit.seen_at:
                raise EmergencyError(_("No doctor has seen them yet."))
            _require_case(visit)
        if disposition == Disposition.REFERRED and not (note or "").strip():
            raise EmergencyError(_("Write where they are going."))
        return _close(visit, disposition, note, actor)


@transaction.atomic
def admitted(visit, admission, *, actor=None):
    """The ward has them. Called by the admission form when it was opened from a visit."""
    with tenant_context(visit.tenant):
        visit = _lock(visit)
        _require_here(visit)
        if admission.patient_id != visit.patient_id:
            raise EmergencyError(_("That admission is somebody else's."))
        visit.admission = admission
        visit.seen_at = visit.seen_at or timezone.now()
        visit.doctor = visit.doctor or admission.consultant
        return _close(visit, Disposition.ADMITTED, admission.number, actor)


@transaction.atomic
def record_visit_death(visit, *, brought_dead=False, actor=None, **death):
    """Enter the death in the hospital's register and close the visit, together."""
    with tenant_context(visit.tenant):
        visit = _lock(visit)
        _require_here(visit)
        _require_case(visit)
        if not brought_dead and death["died_at"] < visit.arrived_at:
            raise EmergencyError(_("That is before they arrived. Say they were brought dead."))
        record = record_death(patient=visit.patient, branch=visit.branch, actor=actor, **death)
        how = Disposition.BROUGHT_DEAD if brought_dead else Disposition.DIED
        _close(visit, how, record.number, actor)
        return record


# ---------------------------------------------------------------- medico-legal


@transaction.atomic
def save_case(visit, *, actor=None, **fields):
    """Write or add to the case. After signing only the police part can change."""
    with tenant_context(visit.tenant):
        visit = _lock(visit)
        case = MedicoLegalCase.objects.select_for_update(of=("self",)).filter(visit=visit).first()
        if case is None:
            case = MedicoLegalCase(tenant=visit.tenant, visit=visit)
        allowed = MedicoLegalCase.POLICE
        if not case.is_signed:
            allowed = MedicoLegalCase.MEDICAL + MedicoLegalCase.POLICE
        for name in allowed:
            if name in fields:
                setattr(case, name, fields[name])
        for name in ("happened_at", "informed_at"):
            if getattr(case, name) and getattr(case, name) > timezone.now():
                raise EmergencyError(_("That time has not come yet."))
        case.full_clean(exclude=["tenant", "number"])
        if not case.number:
            case.number = DocumentSeries.take("medico_legal", tenant=visit.tenant, branch=visit.branch)
        case.save()
        if not visit.is_mlc:
            visit.is_mlc = True
            visit.save(update_fields=["is_mlc", "updated_at"])
        return case


@transaction.atomic
def sign_case(case, *, doctor, actor=None):
    with tenant_context(case.tenant):
        case = MedicoLegalCase.objects.select_for_update(of=("self",)).get(pk=case.pk)
        if case.is_signed:
            raise EmergencyError(_("It is already signed."))
        if doctor is None:
            raise EmergencyError(_("Only a doctor can sign a medico-legal case."))
        if not case.opinion.strip():
            raise EmergencyError(_("Write an opinion first."))
        case.sign_as(doctor, actor)
        case.save()
        return case


# ------------------------------------------------------------------- the board


def board(branch=None):
    """Who is here: not yet triaged first, then the sickest, then the longest waiting."""
    visits = EmergencyVisit.objects.here().select_related("patient", "doctor__user", "branch")
    if branch is not None:
        visits = visits.filter(branch=branch)
    visits = list(visits.prefetch_related("patient__allergies"))
    visits.sort(key=lambda v: (v.level is not None, v.level or 0, v.arrived_at))
    return {
        "visits": visits,
        "untriaged": sum(1 for v in visits if v.level is None),
        "waiting": sum(1 for v in visits if v.level and not v.seen_at),
        "overdue": sum(1 for v in visits if v.is_overdue),
        "with_doctor": sum(1 for v in visits if v.seen_at),
    }
