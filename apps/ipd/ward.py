"""What is written at the bedside: rounds, notes, readings, fluids, medicines, diet."""

import re
from datetime import datetime, time, timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.core.uploads import MAX_FILE_BYTES, identify
from apps.emr.services import record_vitals

from .models import (
    USUAL_TIMES,
    AdmissionStatus,
    ConsentForm,
    DietOrder,
    DoseKind,
    DoseStatus,
    FluidDirection,
    FluidEntry,
    MedicationDose,
    MedicationOrder,
    NursingNote,
    NursingShift,
    WardRound,
)
from .services import IpdError

#: How early a dose may be charted. Signing the 22:00 round at 18:00, to get it over
#: with, is the commonest way a medicine chart comes to say something untrue.
EARLY = timedelta(minutes=60)
#: After this, a dose nobody has charted is shown as late.
LATE = timedelta(minutes=60)


def require_in_house(admission):
    if not admission.is_in_house:
        raise IpdError(_("They are no longer in the hospital."))


def _not_in_future(moment):
    if moment and moment > timezone.now() + timedelta(minutes=5):
        raise IpdError(_("That time has not come yet."))


def _during_stay(admission, moment):
    _not_in_future(moment)
    if moment and moment < admission.admitted_at - timedelta(minutes=5):
        raise IpdError(_("That is before they were admitted."))


# ------------------------------------------------------------------ rounds and notes


def add_round(admission, *, doctor, note, plan="", is_chargeable=True, seen_at=None, actor=None):
    require_in_house(admission)
    _during_stay(admission, seen_at)
    if not (note or "").strip():
        raise IpdError(_("Write what you found."))
    with tenant_context(admission.tenant):
        return WardRound.objects.create(
            tenant=admission.tenant,
            admission=admission,
            doctor=doctor,
            note=note.strip(),
            plan=(plan or "").strip(),
            is_chargeable=is_chargeable,
            seen_at=seen_at or timezone.now(),
            written_by=actor,
        )


def shift_at(moment=None):
    """Which shift it is. 8 to 2, 2 to 8, and the night, as most wards here run it."""
    hour = timezone.localtime(moment or timezone.now()).hour
    if 8 <= hour < 14:
        return NursingShift.MORNING
    return NursingShift.EVENING if 14 <= hour < 20 else NursingShift.NIGHT


def add_nursing_note(admission, *, note, shift="", is_handover=False, actor=None):
    require_in_house(admission)
    if not (note or "").strip():
        raise IpdError(_("The note is empty."))
    with tenant_context(admission.tenant):
        return NursingNote.objects.create(
            tenant=admission.tenant,
            admission=admission,
            note=note.strip(),
            shift=shift if shift in NursingShift.values else shift_at(),
            is_handover=is_handover,
            written_by=actor,
        )


def add_vitals(admission, *, actor=None, **readings):
    """The same `Vitals` the clinic uses, so one chart shows both."""
    require_in_house(admission)
    if not any(value not in (None, "") for name, value in readings.items() if name != "note"):
        raise IpdError(_("Enter at least one reading."))
    return record_vitals(
        patient=admission.patient, tenant=admission.tenant, actor=actor, admission=admission, **readings
    )


# ------------------------------------------------------------------------- fluids


def add_fluid(admission, *, kind, millilitres, recorded_at=None, note="", actor=None):
    require_in_house(admission)
    _during_stay(admission, recorded_at)
    with tenant_context(admission.tenant):
        entry = FluidEntry(
            tenant=admission.tenant,
            admission=admission,
            kind=kind,
            millilitres=millilitres,
            recorded_at=recorded_at or timezone.now(),
            note=(note or "").strip()[:160],
            recorded_by=actor,
        )
        entry.full_clean(exclude=["tenant", "direction"])
        entry.save()
        return entry


def fluid_balance(admission, *, days=7):
    """In, out and the difference for each day, newest first. Struck entries do not count."""
    totals = {}
    for entry in admission.fluids.standing():
        day = timezone.localtime(entry.recorded_at).date()
        row = totals.setdefault(day, {"day": day, "in": 0, "out": 0})
        row["in" if entry.direction == FluidDirection.IN else "out"] += entry.millilitres
    rows = [totals[day] for day in sorted(totals, reverse=True)][:days]
    for row in rows:
        row["balance"] = row["in"] - row["out"]
    return rows


def strike(entry, *, reason, actor=None):
    """Cross out a fluid entry or a dose. It stays on the chart, with the reason."""
    if not (reason or "").strip():
        raise IpdError(_("Say why it is being struck out."))
    if entry.struck_at:
        raise IpdError(_("That entry is already struck out."))
    with tenant_context(entry.tenant):
        entry.struck_at = timezone.now()
        entry.struck_by = actor
        entry.strike_reason = reason.strip()[:200]
        entry.save(update_fields=["struck_at", "struck_by", "strike_reason", "updated_at"])
        return entry


# ---------------------------------------------------------------------- medicines


def parse_times(text):
    """ "8, 14:00 and 22.00" into ["08:00", "14:00", "22:00"]. Also takes "1+0+1"."""
    text = (text or "").strip()
    if text in USUAL_TIMES:
        return list(USUAL_TIMES[text])
    found = set()
    for piece in re.split(r"[,;\s]+|\band\b", text):
        if not piece:
            continue
        match = re.fullmatch(r"(\d{1,2})(?:[:.](\d{2}))?", piece)
        if not match or int(match[1]) > 23 or int(match[2] or 0) > 59:
            raise IpdError(
                _("“%(piece)s” is not a time. Write them like 08:00, 14:00, 22:00.") % {"piece": piece}
            )
        found.add(f"{int(match[1]):02d}:{int(match[2] or 0):02d}")
    return sorted(found)


def allergy_conflicts(patient, *, medicine=None, written_as=""):
    """Recorded allergies that this medicine's name or generic name runs into.

    A match on words, not pharmacology. It catches "penicillin" against "Penicillin V"
    and it does not know that amoxicillin is one; nothing on the screen may suggest
    that it does.
    """
    names = [written_as]
    if medicine is not None:
        names += [medicine.brand_name, medicine.generic_name]
    names = [name.strip().lower() for name in names if name and name.strip()]
    hits = []
    for allergy in patient.allergies.all():
        substance = allergy.substance.strip().lower()
        if len(substance) >= 3 and any(substance in name or name in substance for name in names):
            hits.append(allergy)
    return hits


@transaction.atomic
def order_medicine(
    admission,
    *,
    doctor,
    dose,
    medicine=None,
    written_as="",
    route="oral",
    kind=DoseKind.REGULAR,
    times="",
    max_per_day=None,
    instructions="",
    ends_on=None,
    allergy_override="",
    actor=None,
):
    if admission.status != AdmissionStatus.ADMITTED:
        raise IpdError(_("New medicines can only be ordered for somebody who is staying."))
    written_as = str(medicine) if medicine is not None else (written_as or "").strip()
    if not written_as:
        raise IpdError(_("Choose a medicine, or write its name."))
    if not (dose or "").strip():
        raise IpdError(_("Write the dose."))
    if ends_on and ends_on < timezone.localdate():
        raise IpdError(_("The last day has already passed."))

    times = parse_times(times) if kind == DoseKind.REGULAR else []
    if kind == DoseKind.REGULAR and not times:
        raise IpdError(_("Write the times it is given, or choose “when needed” or “once, now”."))

    with tenant_context(admission.tenant):
        hits = allergy_conflicts(admission.patient, medicine=medicine, written_as=written_as)
        if hits and not (allergy_override or "").strip():
            raise IpdError(
                _(
                    "Recorded allergy: %(names)s. Write why it is being given anyway, or choose something else."
                )
                % {"names": ", ".join(a.substance for a in hits)}
            )
        order = MedicationOrder(
            tenant=admission.tenant,
            admission=admission,
            doctor=doctor,
            medicine=medicine,
            written_as=written_as[:200],
            dose=dose.strip(),
            route=route,
            kind=kind,
            times=times,
            max_per_day=max_per_day if kind == DoseKind.PRN else None,
            instructions=(instructions or "").strip(),
            ends_on=ends_on if kind == DoseKind.REGULAR else None,
            allergy_override=allergy_override.strip()[:200] if hits else "",
            ordered_by=actor,
        )
        order.full_clean(exclude=["tenant", "times"])
        order.save()
        return order


def stop_medicine(order, *, reason, actor=None):
    if not (reason or "").strip():
        raise IpdError(_("Say why it is being stopped."))
    if not order.is_running:
        raise IpdError(_("That medicine is already stopped."))
    with tenant_context(order.tenant):
        order.stopped_at = timezone.now()
        order.stopped_by = actor
        order.stop_reason = reason.strip()[:200]
        order.save(update_fields=["stopped_at", "stopped_by", "stop_reason", "updated_at"])
        return order


@transaction.atomic
def record_dose(order, *, status, due_at=None, reason="", actor=None):
    """Chart one dose: given, or not given and why.

    A regular dose belongs to a due time that the order actually has, can be charted
    an hour early at most, and once. "When needed" doses have no due time and are
    counted against the day's maximum instead.
    """
    if status not in DoseStatus.values:
        raise IpdError(_("Say whether it was given."))
    if status != DoseStatus.GIVEN and not (reason or "").strip():
        raise IpdError(_("Say why it was not given."))
    require_in_house(order.admission)

    with tenant_context(order.tenant):
        order = MedicationOrder.objects.select_for_update(of=("self",)).get(pk=order.pk)
        now = timezone.now()
        if order.kind == DoseKind.PRN:
            due_at = None
            if not order.is_running:
                raise IpdError(_("That medicine has been stopped."))
            if status == DoseStatus.GIVEN and order.max_per_day:
                given = order.doses.standing().filter(
                    status=DoseStatus.GIVEN, recorded_at__gt=now - timedelta(hours=24)
                )
                if given.count() >= order.max_per_day:
                    raise IpdError(
                        _("Already given %(n)s times in 24 hours, which is the most the doctor allowed.")
                        % {"n": order.max_per_day}
                    )
        else:
            if due_at is None or due_at not in order.due_times(timezone.localtime(due_at).date()):
                raise IpdError(_("That dose is not on the chart."))
            if due_at - now > EARLY:
                raise IpdError(_("Too early to chart that dose."))

        try:
            with transaction.atomic():
                return MedicationDose.objects.create(
                    tenant=order.tenant,
                    order=order,
                    due_at=due_at,
                    status=status,
                    reason=(reason or "").strip()[:200],
                    recorded_by=actor,
                )
        except IntegrityError as exc:
            raise IpdError(_("Somebody has already charted that dose.")) from exc


def _cell(order, due, dose, now):
    """One box on the chart: what was due and what became of it."""
    if dose is not None:
        state = dose.status
    elif now < due - EARLY:
        state = "later"
    else:
        state = "late" if now > due + LATE else "due"
    return {"order": order, "due_at": due, "dose": dose, "state": state, "open": state in ("due", "late")}


def medicine_chart(admission, day):
    """The medication administration record for one day, one row per order."""
    now = timezone.now()
    start = timezone.make_aware(datetime.combine(day, time.min), timezone.get_current_timezone())
    end = start + timedelta(days=1)
    rows = []
    orders = admission.medication_orders.select_related("doctor__user", "medicine").prefetch_related(
        "doses__recorded_by"
    )
    for order in orders:
        if order.started_at >= end or (order.stopped_at and order.stopped_at < start):
            continue
        doses = list(order.doses.all())
        standing = {d.due_at: d for d in doses if d.struck_at is None and d.due_at}
        rows.append(
            {
                "order": order,
                # And whatever was charted: a dose given at 21:30 for 22:00 was given,
                # even if the order was stopped at 21:45 and 22:00 is no longer due.
                "cells": [
                    _cell(order, due, standing.get(due), now)
                    for due in sorted({*order.due_times(day), *(d for d in standing if start <= d < end)})
                ],
                "as_needed": [
                    d for d in doses if d.due_at is None and not d.struck_at and start <= d.recorded_at < end
                ],
                "struck": [d for d in doses if d.struck_at and start <= (d.due_at or d.recorded_at) < end],
            }
        )
    # Running orders first, so what matters tonight is not under last week's.
    return sorted(rows, key=lambda row: not row["order"].is_running)


def doses_due(branch=None, ward=None, *, now=None):
    """The medicine round: every dose due or late across the wards, oldest first."""
    now = now or timezone.now()
    orders = (
        MedicationOrder.objects.running()
        .filter(admission__status__in=(AdmissionStatus.ADMITTED, AdmissionStatus.LEAVING))
        .exclude(kind=DoseKind.PRN)
        .select_related("admission__patient")
        .prefetch_related("doses", "admission__stays__bed__room__ward", "admission__patient__allergies")
    )
    if branch is not None:
        orders = orders.filter(admission__branch=branch)
    today = timezone.localtime(now).date()
    due = []
    for order in orders:
        stay = order.admission.current_stay
        if ward is not None and (stay is None or stay.bed.room.ward_id != ward.pk):
            continue
        done = {d.due_at for d in order.doses.all() if d.struck_at is None}
        # Yesterday as well: the 22:00 dose is still owed at one in the morning.
        for day in (today - timedelta(days=1), today):
            for moment in order.due_times(day):
                if moment in done or moment > now + EARLY or moment < now - timedelta(hours=12):
                    continue
                due.append({**_cell(order, moment, None, now), "bed": stay.bed if stay else None})
    return sorted(due, key=lambda cell: cell["due_at"])


# ----------------------------------------------------------------- diet and consent


@transaction.atomic
def order_diet(admission, *, kind, instructions="", actor=None):
    """A new diet ends the old one at the same moment, so the kitchen never has two."""
    require_in_house(admission)
    with tenant_context(admission.tenant):
        now = timezone.now()
        admission.diets.filter(ended_at__isnull=True).update(ended_at=now)
        diet = DietOrder(
            tenant=admission.tenant,
            admission=admission,
            kind=kind,
            instructions=(instructions or "").strip()[:200],
            started_at=now,
            ordered_by=actor,
        )
        diet.full_clean(exclude=["tenant"])
        diet.save()
        return diet


def prepare_consent(admission, *, title, body, actor=None):
    require_in_house(admission)
    if not (title or "").strip() or not (body or "").strip():
        raise IpdError(_("A consent form needs a title and its wording."))
    with tenant_context(admission.tenant):
        return ConsentForm.objects.create(
            tenant=admission.tenant,
            admission=admission,
            title=title.strip()[:160],
            body=body.strip(),
            prepared_by=actor,
        )


def answer_consent(
    consent,
    *,
    signed_by_name,
    signed_by_relation="",
    witness_name="",
    is_refused=False,
    scan=None,
    actor=None,
):
    """Record what came back on paper. A refusal is an answer, and is kept like one."""
    if consent.is_answered:
        raise IpdError(_("That form has already been answered. Prepare a new one."))
    if not (signed_by_name or "").strip():
        raise IpdError(_("Write who signed it."))
    if not (witness_name or "").strip():
        raise IpdError(_("A consent needs a witness."))
    if scan:
        if scan.size > MAX_FILE_BYTES:
            raise IpdError(_("That file is too large."))
        _kind, extension = identify(scan)
        scan.name = f"{scan.name.rsplit('.', 1)[0]}{extension}"
    with tenant_context(consent.tenant):
        consent.signed_at = timezone.now()
        consent.signed_by_name = signed_by_name.strip()[:150]
        consent.signed_by_relation = (signed_by_relation or "").strip()[:60]
        consent.witness_name = witness_name.strip()[:150]
        consent.is_refused = bool(is_refused)
        consent.recorded_by = actor
        if scan:
            consent.scan = scan
        consent.save()
        return consent
