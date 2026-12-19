"""Beds: giving them, moving between them, and getting them back.

Everything that writes `Bed.status` is in this file. The status is a convenience for
the board; the truth is the open `BedStay`. Keeping both in one transaction, in one
place, is what stops a board showing a vacant bed with somebody asleep in it.

Charges are in `billing.py`, bedside entries in `ward.py`, leaving in `leaving.py`.
"""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.events import announce
from apps.core.tenancy import tenant_context
from apps.masters.models import Bed, BedStatus, DocumentSeries, WardGender

from .models import (
    Admission,
    AdmissionSource,
    AdmissionStatus,
    BedReservation,
    BedStay,
)


class IpdError(ValidationError):
    """A refusal somebody on the ward can act on."""


def lock_admission(admission):
    """This admission, read again under a lock, so two screens cannot both act on it."""
    return (
        Admission.objects.select_for_update(of=("self",))
        .select_related("patient", "branch", "consultant__user")
        .get(pk=admission.pk)
    )


def _lock_bed(bed):
    return (
        Bed.objects.select_for_update(of=("self",))
        .select_related("room__ward__floor__block", "bed_type")
        .get(pk=bed.pk)
    )


def current_admission(patient):
    """The stay this patient is in the middle of, or None."""
    return Admission.objects.in_house().filter(patient=patient).first()


# ---------------------------------------------------------------- can they go here


def why_not_this_bed(bed, patient, branch):
    """Why this patient cannot have this bed, in words, or an empty string.

    The same question is asked twice -- to grey out beds on the form, and again under
    a lock when the form comes back -- so it is answered in one place.
    """
    if not bed.is_active:
        return _("%(bed)s is not in use.") % {"bed": bed}
    if bed.status == BedStatus.OCCUPIED:
        return _("%(bed)s already has somebody in it.") % {"bed": bed}
    if bed.status == BedStatus.CLEANING:
        return _("%(bed)s is still being cleaned.") % {"bed": bed}
    if bed.status == BedStatus.BLOCKED:
        return _("%(bed)s is out of service.") % {"bed": bed}

    ward = bed.room.ward
    if ward.floor.block.branch_id != branch.pk:
        return _("%(bed)s is at another branch.") % {"bed": bed}
    if ward.gender == WardGender.MALE and patient.gender == "female":
        return _("%(ward)s is a men's ward.") % {"ward": ward}
    if ward.gender == WardGender.FEMALE and patient.gender == "male":
        return _("%(ward)s is a women's ward.") % {"ward": ward}
    if ward.gender == WardGender.CHILD and (patient.age_years or 0) >= 18:
        return _("%(ward)s is a children's ward.") % {"ward": ward}

    if bed.status == BedStatus.RESERVED:
        held = bed.reservations.filter(ended_at__isnull=True).first()
        # One that has run out holds nothing: they did not come, and somebody else has.
        if held and not held.has_lapsed and held.patient_id != patient.pk:
            return _("%(bed)s is held for %(name)s. Release it first.") % {
                "bed": bed,
                "name": held.held_for,
            }
    return ""


def free_beds(branch):
    """Beds somebody could go into now or that are being held, for the pickers."""
    return (
        Bed.objects.active()
        .filter(status__in=(BedStatus.VACANT, BedStatus.RESERVED), room__ward__floor__block__branch=branch)
        .select_related("room__ward", "bed_type")
        .order_by("room__ward__name", "room__number", "number")
    )


def _occupy(bed, admission, *, actor=None, reason=""):
    """Put somebody in a bed already locked and checked."""
    bed.reservations.filter(ended_at__isnull=True).update(ended_at=timezone.now())
    stay = BedStay.objects.create(
        tenant=admission.tenant, admission=admission, bed=bed, moved_by=actor, reason=reason[:200]
    )
    bed.status = BedStatus.OCCUPIED
    bed.save(update_fields=["status", "updated_at"])
    return stay


def vacate(admission, *, when=None):
    """Close the open stay and send the bed for cleaning. Never straight to vacant:
    the next patient should not be the one who finds out it was not changed."""
    stay = BedStay.objects.filter(admission=admission, ended_at__isnull=True).select_related("bed").first()
    if stay is None:
        return None
    stay.ended_at = when or timezone.now()
    stay.save(update_fields=["ended_at", "updated_at"])
    bed = _lock_bed(stay.bed)
    bed.status = BedStatus.CLEANING
    bed.save(update_fields=["status", "updated_at"])
    return bed


# --------------------------------------------------------------- admit and transfer


@transaction.atomic
def admit(
    *,
    tenant,
    patient,
    branch,
    bed,
    consultant,
    reason,
    actor=None,
    source=AdmissionSource.DIRECT,
    consultation=None,
    department=None,
    **details,
):
    """Take somebody in and give them a bed, together or not at all."""
    with tenant_context(tenant):
        if patient.is_deceased:
            raise IpdError(_("This patient is recorded as deceased."))
        open_one = current_admission(patient)
        if open_one is not None:
            raise IpdError(
                _("%(name)s is already admitted, as %(number)s.")
                % {"name": patient.full_name, "number": open_one.number}
            )
        if not (reason or "").strip():
            raise IpdError(_("Write why they are being admitted."))

        bed = _lock_bed(bed)
        problem = why_not_this_bed(bed, patient, branch)
        if problem:
            raise IpdError(problem)

        admission = Admission.objects.create(
            tenant=tenant,
            number=DocumentSeries.take("ipd_admission", tenant=tenant, branch=branch),
            patient=patient,
            branch=branch,
            consultant=consultant,
            department=department or consultant.department,
            source=source,
            consultation=consultation,
            reason=reason.strip(),
            admitted_by=actor,
            **details,
        )
        _occupy(bed, admission, actor=actor)
        announce("admitted", admission, bed=bed)
        return admission


@transaction.atomic
def transfer(admission, *, bed, reason, actor=None):
    """Move to another bed. The old one goes to be cleaned; the move stays on record."""
    if not (reason or "").strip():
        raise IpdError(_("Say why they are moving."))
    with tenant_context(admission.tenant):
        admission = lock_admission(admission)
        if not admission.is_in_house:
            raise IpdError(_("They are no longer in the hospital."))
        stay = BedStay.objects.filter(admission=admission, ended_at__isnull=True).first()
        if stay and stay.bed_id == bed.pk:
            raise IpdError(_("They are already in that bed."))

        bed = _lock_bed(bed)
        problem = why_not_this_bed(bed, admission.patient, admission.branch)
        if problem:
            raise IpdError(problem)

        # The same instant closes one and opens the other, so no minute of the stay
        # belongs to two beds or to none.
        moment = timezone.now()
        vacate(admission, when=moment)
        new = _occupy(bed, admission, actor=actor, reason=reason.strip())
        BedStay.objects.filter(pk=new.pk).update(started_at=moment)
        new.started_at = moment
        return new


@transaction.atomic
def change_consultant(admission, *, doctor, actor=None):
    with tenant_context(admission.tenant):
        admission = lock_admission(admission)
        if not admission.is_in_house:
            raise IpdError(_("They are no longer in the hospital."))
        admission.consultant = doctor
        admission.save(update_fields=["consultant", "updated_at"])
        return admission


@transaction.atomic
def cancel_admission(admission, *, reason, actor=None):
    """Undo an admission made by mistake.

    Only while nothing has been done for the patient. After a dose or a round it was
    not a mistake, it was a stay, and it ends by being discharged.
    """
    if not (reason or "").strip():
        raise IpdError(_("Say why it is being cancelled."))
    with tenant_context(admission.tenant):
        admission = lock_admission(admission)
        if admission.status != AdmissionStatus.ADMITTED:
            raise IpdError(_("Only somebody still admitted can have the admission cancelled."))
        treated = (
            admission.rounds.exists()
            or admission.nursing_notes.exists()
            or admission.fluids.exists()
            or admission.medication_orders.filter(doses__isnull=False).exists()
        )
        if treated:
            raise IpdError(_("Care has already been recorded. Discharge them instead."))

        vacate(admission)
        admission.charges.standing().update(
            voided_at=timezone.now(), voided_by=actor, void_reason=_("Admission cancelled")
        )
        admission.medication_orders.running().update(
            stopped_at=timezone.now(), stopped_by=actor, stop_reason=_("Admission cancelled")
        )
        admission.status = AdmissionStatus.CANCELLED
        admission.cancelled_reason = reason.strip()[:200]
        admission.save(update_fields=["status", "cancelled_reason", "updated_at"])
        return admission


# -------------------------------------------------------------------- the bed itself


@transaction.atomic
def reserve_bed(bed, *, held_for="", patient=None, hours=6, actor=None):
    held_for = (held_for or "").strip() or (patient.full_name if patient else "")
    if not held_for:
        raise IpdError(_("Say who the bed is for."))
    with tenant_context(bed.tenant):
        bed = _lock_bed(bed)
        if bed.status != BedStatus.VACANT or not bed.is_active:
            raise IpdError(_("Only a vacant bed can be held."))
        bed.status = BedStatus.RESERVED
        bed.save(update_fields=["status", "updated_at"])
        return BedReservation.objects.create(
            tenant=bed.tenant,
            bed=bed,
            patient=patient,
            held_for=held_for[:160],
            until=timezone.now() + timedelta(hours=min(max(int(hours or 6), 1), 72)),
            reserved_by=actor,
        )


#: The moves a person may make by hand. Into and out of "occupied" is not among them:
#: that follows from admitting, transferring and discharging, and nothing else.
BED_MOVES = {
    "release": (BedStatus.RESERVED, BedStatus.VACANT),
    "clean": (BedStatus.CLEANING, BedStatus.VACANT),
    "block": (BedStatus.VACANT, BedStatus.BLOCKED),
    "unblock": (BedStatus.BLOCKED, BedStatus.CLEANING),
}


@transaction.atomic
def move_bed(bed, action, *, actor=None):
    """Release, mark clean, take out of service, put back."""
    if action not in BED_MOVES:
        raise IpdError(_("That is not something a bed can do."))
    before, after = BED_MOVES[action]
    with tenant_context(bed.tenant):
        bed = _lock_bed(bed)
        if bed.status != before:
            raise IpdError(_("%(bed)s has changed since the board was drawn. Look again.") % {"bed": bed})
        if action == "release":
            bed.reservations.filter(ended_at__isnull=True).update(ended_at=timezone.now())
        bed.status = after
        bed.save(update_fields=["status", "updated_at"])
        return bed


def release_lapsed_reservations(tenant):
    """Give back beds held for people who never came. Returns how many."""
    with tenant_context(tenant):
        lapsed = BedReservation.objects.filter(
            ended_at__isnull=True, until__lt=timezone.now()
        ).select_related("bed")
        count = 0
        for reservation in lapsed:
            move_bed(reservation.bed, "release")
            count += 1
        return count


def board(branch=None, ward=None):
    """Every bed in use, grouped by ward, with who is in it. Two queries, however many beds."""
    beds = (
        Bed.objects.active()
        .select_related("room__ward__floor__block", "bed_type")
        .order_by("room__ward__name", "room__number", "number")
    )
    if branch is not None:
        beds = beds.filter(room__ward__floor__block__branch=branch)
    if ward is not None:
        beds = beds.filter(room__ward=ward)
    beds = list(beds)

    stays = {
        stay.bed_id: stay
        for stay in BedStay.objects.filter(bed__in=beds, ended_at__isnull=True).select_related(
            "admission__patient", "admission__consultant__user"
        )
    }
    held = {r.bed_id: r for r in BedReservation.objects.filter(bed__in=beds, ended_at__isnull=True)}

    wards, totals = {}, dict.fromkeys(BedStatus.values, 0)
    for bed in beds:
        bed.stay = stays.get(bed.pk)
        bed.held = held.get(bed.pk)
        totals[bed.status] += 1
        wards.setdefault(bed.room.ward_id, {"ward": bed.room.ward, "beds": []})["beds"].append(bed)
    for entry in wards.values():
        entry["vacant"] = sum(1 for bed in entry["beds"] if bed.status == BedStatus.VACANT)
    usable = len(beds) - totals[BedStatus.BLOCKED]
    return {
        "wards": list(wards.values()),
        "totals": [(value, label, totals[value]) for value, label in BedStatus.choices],
        "occupancy": round(100 * totals[BedStatus.OCCUPIED] / usable) if usable else 0,
        "bed_count": len(beds),
    }
