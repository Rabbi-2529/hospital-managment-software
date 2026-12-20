"""How a stay ends: the summary, the order, the bill, the gate.

Four people are involved and each step waits for the one before it.

1. A doctor signs the discharge summary and **orders the discharge**.
2. Billing **closes the bill**.
3. Accounts **clear** it.
4. The desk **issues the gate pass**, and that is the moment the bed is given up.

Two roads do not go through all four. Somebody who leaves against advice has a reason
in writing instead of a finished summary, and somebody who has walked out has neither a
summary nor a gate pass, only an empty bed that the next patient needs.
"""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.events import announce
from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries

from . import billing
from .models import (
    Admission,
    AdmissionStatus,
    DeathRecord,
    DischargeMedicine,
    DischargeSummary,
    Outcome,
)
from .services import IpdError, lock_admission, vacate

#: Outcomes where a doctor has finished with the patient and can say so in a summary.
NEEDS_SUMMARY = (Outcome.RECOVERED, Outcome.IMPROVED, Outcome.UNCHANGED, Outcome.REFERRED)

SUMMARY_FIELDS = (
    "final_diagnosis",
    "history",
    "investigations",
    "course",
    "procedures",
    "condition",
    "advice",
    "follow_up_on",
    "follow_up_note",
)


# -------------------------------------------------------------------- the summary


def draft_from_record(admission):
    """A first draft of the summary, put together from what is already written down.

    It copies; it does not conclude. "Course in hospital" is the rounds in order for
    the doctor to cut down, because the one thing a draft must not do is sound
    finished.
    """
    note = admission.consultation
    diagnoses = [d.label for d in note.diagnoses.all()] if note else []
    history = [admission.reason]
    if note:
        history += [note.history_present, note.examination]
    rounds = admission.rounds.select_related("doctor__user").order_by("seen_at")
    return {
        "final_diagnosis": "\n".join(diagnoses) or admission.provisional_diagnosis,
        "history": "\n".join(part.strip() for part in history if part and part.strip()),
        "investigations": "\n".join(_results_during(admission)),
        "course": "\n".join(f"{timezone.localtime(r.seen_at):%d %b}: {r.note}" for r in rounds),
        "condition": _last_vitals(admission),
        "advice": "",
        "procedures": "\n".join(_operations(admission)),
    }


def _operations(admission):
    for surgery in (
        admission.surgeries.done().select_related("procedure", "surgeon__user").order_by("started_at")
    ):
        yield (
            f"{timezone.localtime(surgery.started_at):%d %b %Y}: {surgery.title}, "
            f"{surgery.surgeon.display_name} ({surgery.number})"
        )


def _results_during(admission):
    """Released lab results worth repeating, and signed imaging. Nothing unreleased.

    Worth repeating means out of range, or never compared with a range at all: a
    "Positive" carries no flag, and leaving it out of the draft would read as normal.
    """
    from apps.lab.models import LabOrder
    from apps.radiology.models import ImagingStudy

    for order in (
        LabOrder.objects.released()
        .filter(patient=admission.patient, ordered_at__gte=admission.admitted_at)
        .prefetch_related("results__parameter", "items__test")
        .order_by("released_at")
    ):
        tests = ", ".join(item.test.short_name or item.test.name for item in order.items.all())
        notable = [
            f"{r.parameter.name} {r.display_value} {r.unit}".strip() + (f" ({r.flag})" if r.flag else "")
            for r in order.results.all()
            if r.display_value and (r.flag or (r.range_low is None and r.range_high is None))
        ]
        yield f"{timezone.localtime(order.released_at):%d %b} {tests}: " + (
            "; ".join(notable) or str(_("nothing out of range"))
        )
    for study in (
        ImagingStudy.objects.reported()
        .filter(patient=admission.patient, ordered_at__gte=admission.admitted_at)
        .select_related("procedure", "report")
        .order_by("reported_at")
    ):
        yield f"{timezone.localtime(study.reported_at):%d %b} {study.procedure.name}: {study.report.impression}"


def _last_vitals(admission):
    last = admission.vitals.order_by("-taken_at").first()
    if last is None:
        return ""
    bits = [
        (_("BP"), last.blood_pressure),
        (_("pulse"), last.pulse),
        (_("temperature"), last.temperature),
        (_("SpO2"), last.spo2),
    ]
    return ", ".join(f"{label} {value}" for label, value in bits if value)


@transaction.atomic
def save_summary(admission, *, medicines=None, actor=None, **fields):
    with tenant_context(admission.tenant):
        admission = lock_admission(admission)
        if not admission.is_in_house:
            raise IpdError(_("They are no longer in the hospital."))
        summary = DischargeSummary.objects.filter(admission=admission).first() or DischargeSummary(
            tenant=admission.tenant, admission=admission
        )
        if summary.is_signed:
            raise IpdError(_("The summary is signed. Reopen it to change it."))
        for name in SUMMARY_FIELDS:
            if name in fields:
                setattr(summary, name, fields[name] or (None if name == "follow_up_on" else ""))
        summary.save()
        if medicines is not None:
            summary.medicines.all().delete()
            for position, line in enumerate(m for m in medicines if (m.get("written_as") or "").strip()):
                DischargeMedicine.objects.create(
                    tenant=admission.tenant,
                    summary=summary,
                    position=position,
                    **{key: (value or "").strip() for key, value in line.items()},
                )
        return summary


@transaction.atomic
def sign_summary(admission, *, doctor, actor=None):
    if doctor is None:
        raise IpdError(_("Only a doctor can sign a discharge summary."))
    with tenant_context(admission.tenant):
        summary = DischargeSummary.objects.select_for_update(of=("self",)).filter(admission=admission).first()
        if summary is None:
            raise IpdError(_("Write the summary before signing it."))
        if summary.is_signed:
            raise IpdError(_("It is already signed."))
        if not summary.final_diagnosis.strip():
            raise IpdError(_("A discharge summary needs a final diagnosis."))
        summary.sign_as(doctor, actor)
        summary.save()
        return summary


@transaction.atomic
def unsign_summary(admission, *, actor=None):
    """Take the signature off, while the patient is still here and has no copy to keep."""
    with tenant_context(admission.tenant):
        admission = lock_admission(admission)
        if not admission.is_in_house:
            raise IpdError(_("They have left with it. It can no longer be changed."))
        summary = DischargeSummary.objects.filter(admission=admission).first()
        if summary is None or not summary.is_signed:
            raise IpdError(_("There is no signed summary to reopen."))
        if admission.status == AdmissionStatus.LEAVING:
            raise IpdError(_("Discharge has been ordered on the strength of it. Take that back first."))
        summary.signed_at = None
        summary.signed_by = None
        summary.signer_name = summary.signer_qualifications = summary.signer_registration = ""
        summary.save()
        return summary


# ---------------------------------------------------------------------- the order


@transaction.atomic
def order_discharge(admission, *, outcome, note="", actor=None):
    """A doctor says they may go, and on what terms."""
    if outcome not in Outcome.values:
        raise IpdError(_("Choose how the stay ended."))
    with tenant_context(admission.tenant):
        admission = lock_admission(admission)
        if admission.status != AdmissionStatus.ADMITTED:
            raise IpdError(_("Discharge has already been ordered, or they have left."))

        dead = DeathRecord.objects.filter(admission=admission).exists()
        if outcome == Outcome.DIED and not dead:
            raise IpdError(_("Fill in the death record first."))
        if dead and outcome != Outcome.DIED:
            raise IpdError(_("A death is recorded for this stay."))
        if outcome in NEEDS_SUMMARY:
            summary = DischargeSummary.objects.filter(admission=admission).first()
            if summary is None or not summary.is_signed:
                raise IpdError(_("Sign the discharge summary first. It is what they leave with."))
        if outcome in (Outcome.LAMA, Outcome.ABSCONDED) and not (note or "").strip():
            raise IpdError(_("Write down what happened."))

        now = timezone.now()
        admission.status = AdmissionStatus.LEAVING
        admission.outcome = outcome
        admission.discharge_note = (note or "").strip()[:250]
        admission.discharge_ordered_at = now
        admission.discharge_ordered_by = actor
        admission.save(
            update_fields=[
                "status",
                "outcome",
                "discharge_note",
                "discharge_ordered_at",
                "discharge_ordered_by",
                "updated_at",
            ]
        )
        if outcome in (Outcome.DIED, Outcome.ABSCONDED):
            # Nobody to give them to. Everybody else keeps their medicines until the
            # gate: an order at ten and a taxi at six is eight hours of doses.
            _stop_everything(admission, actor, now)
        return admission


def _stop_everything(admission, actor, now):
    admission.medication_orders.running().update(
        stopped_at=now, stopped_by=actor, stop_reason=admission.get_outcome_display()
    )
    admission.diets.filter(ended_at__isnull=True).update(ended_at=now)


@transaction.atomic
def take_back_discharge(admission, *, actor=None):
    """They are staying after all. Not once the bill is closed: reopen that first."""
    with tenant_context(admission.tenant):
        admission = lock_admission(admission)
        if admission.status != AdmissionStatus.LEAVING:
            raise IpdError(_("No discharge has been ordered."))
        if admission.is_bill_closed:
            raise IpdError(_("The bill is closed. Reopen it first."))
        if admission.outcome == Outcome.DIED:
            raise IpdError(_("A death is recorded for this stay."))
        admission.status = AdmissionStatus.ADMITTED
        admission.outcome = ""
        admission.discharge_note = ""
        admission.discharge_ordered_at = None
        admission.discharge_ordered_by = None
        admission.save()
        return admission


# ------------------------------------------------------------------------ the gate


def _issue_bill(admission, actor):
    from apps.billing import ledger

    bill = ledger.stay_bill(admission)
    if bill is not None and bill.lines.exists():
        ledger.issue(bill, actor=actor)


def _another_night_since(moment):
    """Has a midnight passed? With six hours' grace, for a bill settled at eleven at night."""
    now = timezone.now()
    return timezone.localtime(moment).date() < timezone.localdate() and now - moment > timedelta(hours=6)


@transaction.atomic
def release_patient(admission, *, actor=None):
    """Let them go: the gate pass is numbered, the bed is freed, the stay is over."""
    with tenant_context(admission.tenant):
        admission = lock_admission(admission)
        if admission.status != AdmissionStatus.LEAVING:
            raise IpdError(_("A doctor has to order the discharge first."))
        if billing.needs_clearance(admission):
            if not admission.is_bill_closed:
                raise IpdError(_("The bill has not been closed."))
            if not admission.bill_cleared_at:
                raise IpdError(_("Accounts have not cleared the bill."))
            if _another_night_since(admission.bill_finalised_at):
                raise IpdError(
                    _("The bill was closed before last night. Reopen it so the extra day is charged.")
                )
            admission.gate_pass_number = DocumentSeries.take(
                "gate_pass", tenant=admission.tenant, branch=admission.branch
            )
        elif not admission.is_bill_closed:
            # They are gone, the debt is not. Close it so there is a number to chase.
            admission = billing.finalise_bill(admission, actor=actor)
            _issue_bill(admission, actor)
        now = timezone.now()
        _stop_everything(admission, actor, now)
        vacate(admission, when=now)
        admission.status = AdmissionStatus.DISCHARGED
        admission.discharged_at = now
        admission.discharged_by = actor
        admission.save(
            update_fields=["status", "discharged_at", "discharged_by", "gate_pass_number", "updated_at"]
        )
        announce("discharged", admission)
        return admission


# ----------------------------------------------------------------- the death register


@transaction.atomic
def record_death(
    *, patient, certified_by, died_at, immediate_cause, admission=None, branch=None, actor=None, **details
):
    """Enter a death: the register, the certificate number and the patient's own record."""
    if died_at > timezone.now():
        raise IpdError(_("That time has not come yet."))
    if not (immediate_cause or "").strip():
        raise IpdError(_("Write the immediate cause."))
    tenant = patient.tenant
    with tenant_context(tenant):
        if DeathRecord.objects.filter(patient=patient).exists():
            raise IpdError(_("A death is already recorded for this patient."))
        if admission is not None:
            admission = lock_admission(admission)
            if not admission.is_in_house:
                raise IpdError(_("They are no longer in the hospital."))
            if died_at < admission.admitted_at:
                raise IpdError(_("That is before they were admitted."))
            branch = admission.branch
        record = DeathRecord(
            tenant=tenant,
            patient=patient,
            admission=admission,
            certified_by=certified_by,
            died_at=died_at,
            immediate_cause=immediate_cause.strip(),
            **details,
        )
        record.sign_as(certified_by, actor)
        record.full_clean(exclude=["tenant"])
        record.number = DocumentSeries.take(
            "death_certificate", tenant=tenant, branch=branch or patient.branch
        )
        record.save()

        patient.is_deceased = True
        patient.died_on = timezone.localtime(died_at).date()
        patient.save(update_fields=["is_deceased", "died_on", "updated_at"])

        if admission is not None:
            # Discharge may already have been ordered with another outcome this
            # morning. What happened since overrides it.
            if admission.status == AdmissionStatus.LEAVING:
                Admission.objects.filter(pk=admission.pk).update(
                    status=AdmissionStatus.ADMITTED, outcome="", discharge_note=""
                )
            order_discharge(admission, outcome=Outcome.DIED, actor=actor)
        return record


def hand_over_body(record, *, handed_to, relation, nid="", actor=None):
    if record.handed_at:
        raise IpdError(_("The body has already been handed over."))
    if not (handed_to or "").strip() or not (relation or "").strip():
        raise IpdError(_("Write who took the body, and their relationship."))
    with tenant_context(record.tenant):
        record.handed_to = handed_to.strip()[:150]
        record.handed_to_relation = relation.strip()[:60]
        record.handed_to_nid = (nid or "").strip()[:30]
        record.handed_at = timezone.now()
        record.save(
            update_fields=["handed_to", "handed_to_relation", "handed_to_nid", "handed_at", "updated_at"]
        )
        return record
