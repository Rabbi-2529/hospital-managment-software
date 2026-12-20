"""What can happen to an operation, and what has to have happened first.

The order is: asked for, booked, checked on the ward, signed in, timed out, signed out,
finished, written up. Each function below refuses when the one before it has not been
done, and says which. The only way round a check is an emergency, and that is written
down.
"""

from datetime import datetime, time, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.ipd.models import WardRound
from apps.ipd.services import current_admission
from apps.masters.models import DocumentSeries
from apps.pharmacy import stock
from apps.pharmacy.models import MoveKind

from .models import (
    ChecklistItem,
    OperationNote,
    Side,
    Stage,
    StageCheck,
    Surgery,
    SurgeryItem,
    SurgeryStatus,
    TeamMember,
    Theatre,
    Urgency,
)


class TheatreError(ValidationError):
    """A refusal the theatre can act on."""


#: The WHO list, in the words people in the room would use. A hospital edits its own.
DEFAULT_CHECKLIST = {
    Stage.PRE_OP: [
        "Name band checked with the patient",
        "Nothing to eat or drink for long enough",
        "Operation site marked",
        "Jewellery, dentures and nail polish removed",
        "Blood results and scans are with the patient",
        "Pre-operative medicines given",
    ],
    Stage.SIGN_IN: [
        "Patient has said their name, the operation and the side",
        "Consent form seen",
        "Anaesthesia machine and drugs checked",
        "Pulse oximeter on and working",
        "Allergies asked about",
        "Difficult airway considered",
        "Blood available if more than 500 ml may be lost",
    ],
    Stage.TIME_OUT: [
        "Everybody has said their name and role",
        "Patient, operation and side confirmed aloud",
        "Antibiotic given in the last hour, or not needed",
        "Surgeon has said what may go wrong",
        "Instruments confirmed sterile",
        "Scans on display, or not needed",
    ],
    Stage.SIGN_OUT: [
        "Name of the operation done recorded",
        "Instruments, swabs and needles counted and correct",
        "Specimens labelled with the patient's name",
        "Equipment problems reported",
        "Plan for recovery said aloud",
    ],
}


def ensure_default_theatre(tenant, branch):
    with tenant_context(tenant):
        made = False
        if not ChecklistItem.objects.exists():
            for stage, texts in DEFAULT_CHECKLIST.items():
                for position, text in enumerate(texts, start=1):
                    ChecklistItem.objects.create(tenant=tenant, stage=stage, text=text, position=position)
            made = True
        if not Theatre.objects.exists():
            Theatre.objects.create(tenant=tenant, branch=branch, name="Theatre 1")
            made = True
        return made


def _lock(surgery):
    return (
        Surgery.objects.select_for_update(of=("self",))
        .select_related("patient", "procedure__service", "surgeon__user", "theatre", "branch")
        .get(pk=surgery.pk)
    )


# ------------------------------------------------------------- asking and booking


@transaction.atomic
def request_surgery(
    *, tenant, branch, patient, procedure, surgeon, diagnosis, urgency=Urgency.ELECTIVE, actor=None, **details
):
    """Put somebody on the waiting list for an operation."""
    with tenant_context(tenant):
        if patient.is_deceased:
            raise TheatreError(_("This patient is recorded as deceased."))
        if not (diagnosis or "").strip():
            raise TheatreError(_("Write the diagnosis."))
        _check_side(procedure, details.get("side", ""))
        twin = Surgery.objects.filter(
            patient=patient,
            procedure=procedure,
            side=details.get("side", ""),
            status__in=[SurgeryStatus.REQUESTED, SurgeryStatus.BOOKED, SurgeryStatus.IN_THEATRE],
        ).first()
        if twin is not None:
            raise TheatreError(_("They are already down for that, as %(number)s.") % {"number": twin.number})
        admission = current_admission(patient)
        surgery = Surgery(
            tenant=tenant,
            branch=admission.branch if admission else branch,
            patient=patient,
            admission=admission,
            procedure=procedure,
            surgeon=surgeon,
            diagnosis=diagnosis.strip(),
            urgency=urgency,
            requested_by=actor,
            **details,
        )
        surgery.full_clean(exclude=["tenant", "number"])
        surgery.number = DocumentSeries.take("surgery", tenant=tenant, branch=surgery.branch)
        surgery.save()
        return surgery


def _check_side(procedure, side):
    if procedure.has_side and not side:
        raise TheatreError(_("Say which side. %(name)s has two.") % {"name": procedure.name})
    if side and not procedure.has_side:
        raise TheatreError(
            _("%(name)s has no side. Leave it blank, or change the operation list.")
            % {"name": procedure.name}
        )
    if side and side not in Side.values:
        raise TheatreError(_("That is not a side."))


def clashes(surgery, *, theatre, starts_at, ends_at, people=()):
    """Everything already holding that theatre, that patient or one of those people."""
    found = []
    gap = timedelta(minutes=theatre.turnover_minutes)
    # A day either side is enough to catch an overrun without reading the whole diary.
    near = (
        Surgery.objects.holding_a_slot()
        .filter(starts_at__lt=ends_at + gap, starts_at__gt=starts_at - timedelta(days=2))
        .exclude(pk=surgery.pk)
        .select_related("procedure", "patient", "surgeon__user", "theatre")
        .prefetch_related("team__person")
    )
    wanted = {surgery.surgeon.user_id, *[person.pk for person in people]}
    for other in near:
        until = other.busy_until
        when = {
            "from": f"{timezone.localtime(other.starts_at):%H:%M}",
            "to": f"{timezone.localtime(until):%H:%M}",
            "number": other.number,
        }
        if other.theatre_id == theatre.pk and until + gap > starts_at and other.starts_at < ends_at + gap:
            found.append(
                _("%(theatre)s has %(number)s from %(from)s to %(to)s, and %(gap)d minutes to clean.")
                % {**when, "theatre": theatre, "gap": theatre.turnover_minutes}
            )
        if until <= starts_at or other.starts_at >= ends_at:
            continue
        if other.patient_id == surgery.patient_id:
            found.append(_("The patient has %(number)s from %(from)s to %(to)s.") % when)
        theirs = {other.surgeon.user_id: other.surgeon.user}
        theirs.update({member.person_id: member.person for member in other.team.all()})
        for key in wanted & theirs.keys():
            found.append(
                _("%(name)s is in %(number)s from %(from)s to %(to)s.")
                % {**when, "name": theirs[key].full_name}
            )
    return found


@transaction.atomic
def book(surgery, *, theatre, starts_at, minutes=None, team=(), actor=None):
    """Give it a theatre, a time and a team. Booking again moves it.

    `team` is [(person, role)]. The theatre row is locked first, so two desks booking
    the same hour find out about each other.
    """
    with tenant_context(surgery.tenant):
        theatre = Theatre.objects.select_for_update(of=("self",)).get(pk=theatre.pk)
        surgery = _lock(surgery)
        if surgery.status not in (SurgeryStatus.REQUESTED, SurgeryStatus.BOOKED):
            raise TheatreError(_("That operation is %(state)s.") % {"state": surgery.get_status_display()})
        if not theatre.is_active:
            raise TheatreError(_("%(name)s is not in use.") % {"name": theatre})
        if theatre.branch_id != surgery.branch_id:
            raise TheatreError(_("%(name)s is in another branch.") % {"name": theatre})
        if starts_at < timezone.now() - timedelta(minutes=15):
            raise TheatreError(_("That time has passed."))
        ends_at = starts_at + timedelta(minutes=minutes or surgery.procedure.minutes)
        people = [person for person, _role in team]
        if len({p.pk for p in people}) != len(people) or surgery.surgeon.user_id in {p.pk for p in people}:
            raise TheatreError(_("Somebody is on the team twice."))
        problems = clashes(surgery, theatre=theatre, starts_at=starts_at, ends_at=ends_at, people=people)
        if problems:
            raise TheatreError(problems)
        surgery.theatre, surgery.starts_at, surgery.ends_at = theatre, starts_at, ends_at
        surgery.status = SurgeryStatus.BOOKED
        surgery.save(update_fields=["theatre", "starts_at", "ends_at", "status", "updated_at"])
        surgery.team.all().delete()
        for person, role in team:
            TeamMember.objects.create(tenant=surgery.tenant, surgery=surgery, person=person, role=role)
        return surgery


@transaction.atomic
def put_off(surgery, *, reason, cancel=False, actor=None):
    """Give the slot up: back to the waiting list, or off it altogether."""
    if not (reason or "").strip():
        raise TheatreError(_("Say why."))
    with tenant_context(surgery.tenant):
        surgery = _lock(surgery)
        if surgery.status not in (SurgeryStatus.REQUESTED, SurgeryStatus.BOOKED):
            raise TheatreError(_("That operation is %(state)s.") % {"state": surgery.get_status_display()})
        if surgery.status == SurgeryStatus.REQUESTED and not cancel:
            raise TheatreError(_("It has no time to give up yet."))
        surgery.status = SurgeryStatus.CANCELLED if cancel else SurgeryStatus.REQUESTED
        surgery.delay_reason = reason.strip()[:200]
        if not cancel:
            surgery.times_put_off += 1
            surgery.theatre = surgery.starts_at = surgery.ends_at = None
            # Fasting and marking are for one day. They are asked again on the next.
            surgery.checks.all().delete()
        surgery.save()
        return surgery


# ---------------------------------------------------------------------- consent


@transaction.atomic
def attach_consent(surgery, consent=None, *, waiver="", actor=None):
    with tenant_context(surgery.tenant):
        surgery = _lock(surgery)
        if not surgery.is_open or surgery.status == SurgeryStatus.IN_THEATRE:
            raise TheatreError(_("It is too late to change the consent."))
        waiver = (waiver or "").strip()[:250]
        if consent is None and not waiver:
            raise TheatreError(_("Choose the signed consent."))
        if consent is not None:
            if consent.admission.patient_id != surgery.patient_id:
                raise TheatreError(_("That consent is somebody else's."))
            if consent.is_refused:
                raise TheatreError(_("They refused. The operation cannot go ahead on that form."))
            if not consent.is_answered:
                raise TheatreError(_("That form has not been signed yet."))
        elif surgery.urgency != Urgency.EMERGENCY:
            raise TheatreError(_("Only an emergency can go ahead without a signed consent."))
        surgery.consent, surgery.consent_waiver = consent, "" if consent else waiver
        surgery.save(update_fields=["consent", "consent_waiver", "updated_at"])
        return surgery


# --------------------------------------------------------------------- the checks


def checks_done(surgery):
    return set(surgery.checks.values_list("stage", flat=True))


def next_stage(surgery):
    """The check that is due now, or None when the next step is something else."""
    done = checks_done(surgery)
    if surgery.status == SurgeryStatus.BOOKED:
        stages = [Stage.PRE_OP, Stage.SIGN_IN]
    elif surgery.status == SurgeryStatus.IN_THEATRE:
        stages = [Stage.TIME_OUT, Stage.SIGN_OUT]
    else:
        return None
    return next((stage for stage in stages if stage not in done), None)


@transaction.atomic
def record_check(surgery, stage, *, ticked, note="", actor=None):
    """`ticked` holds the ids of the items that were done. Any other needs a reason."""
    with tenant_context(surgery.tenant):
        surgery = _lock(surgery)
        due = next_stage(surgery)
        skipping = surgery.urgency == Urgency.EMERGENCY and due == Stage.PRE_OP and stage == Stage.SIGN_IN
        if stage != due and not skipping:
            if stage in checks_done(surgery):
                raise TheatreError(_("That check is already done."))
            raise TheatreError(
                _("The next check is: %(stage)s.") % {"stage": Stage(due).label}
                if due
                else _("No check is due now.")
            )
        items = list(ChecklistItem.objects.active().filter(stage=stage))
        ticked = {int(pk) for pk in ticked}
        answers = [{"text": item.text, "ok": item.pk in ticked} for item in items]
        note = (note or "").strip()[:250]
        if any(not answer["ok"] for answer in answers) and not note:
            raise TheatreError(_("Something is not ticked. Do it, or write why it was not done."))
        if stage == Stage.SIGN_IN:
            _require_consent(surgery)
        return StageCheck.objects.create(
            tenant=surgery.tenant,
            surgery=surgery,
            stage=stage,
            answers=answers,
            note=note,
            checked_by=actor,
        )


def _require_consent(surgery):
    consent = surgery.consent
    if consent is not None and consent.is_answered and not consent.is_refused:
        return
    if surgery.urgency == Urgency.EMERGENCY and surgery.consent_waiver:
        return
    raise TheatreError(_("There is no signed consent."))


# ------------------------------------------------------------------ in and out


@transaction.atomic
def start(surgery, *, actor=None):
    """The patient is in theatre. From here the stock used is theirs."""
    with tenant_context(surgery.tenant):
        surgery = _lock(surgery)
        if surgery.status != SurgeryStatus.BOOKED:
            raise TheatreError(_("It has to be booked first."))
        if Stage.SIGN_IN not in checks_done(surgery):
            raise TheatreError(_("Sign in has not been done."))
        _require_consent(surgery)
        admission = current_admission(surgery.patient)
        if admission is None:
            raise TheatreError(_("%(name)s has not been admitted.") % {"name": surgery.patient.full_name})
        if admission.is_bill_closed:
            raise TheatreError(_("Their bill is closed. Ask billing to reopen it first."))
        inside = Surgery.objects.on_the_table().filter(theatre=surgery.theatre).first()
        if inside is not None:
            raise TheatreError(
                _("%(number)s is still in %(theatre)s.")
                % {"number": inside.number, "theatre": surgery.theatre}
            )
        surgery.admission = admission
        surgery.status = SurgeryStatus.IN_THEATRE
        surgery.started_at = timezone.now()
        service = surgery.procedure.service
        price = service.price_for(branch=surgery.branch, on=timezone.localdate()) if service else None
        surgery.price = price or Decimal(0)
        surgery.save()
        return surgery


@transaction.atomic
def finish(surgery, *, actor=None):
    with tenant_context(surgery.tenant):
        surgery = _lock(surgery)
        if surgery.status != SurgeryStatus.IN_THEATRE:
            raise TheatreError(_("It has not started."))
        done = checks_done(surgery)
        for stage in (Stage.TIME_OUT, Stage.SIGN_OUT):
            if stage not in done:
                raise TheatreError(_("%(stage)s has not been done.") % {"stage": stage.label})
        surgery.status = SurgeryStatus.DONE
        surgery.finished_at = timezone.now()
        surgery.save(update_fields=["status", "finished_at", "updated_at"])
        OperationNote.objects.get_or_create(tenant=surgery.tenant, surgery=surgery)
        return surgery


# --------------------------------------------------------------- what was used


def _items_open(surgery):
    if surgery.status not in (SurgeryStatus.IN_THEATRE, SurgeryStatus.DONE):
        raise TheatreError(_("The operation has not started."))
    if surgery.admission.is_bill_closed:
        raise TheatreError(_("Their bill is closed. Ask billing to reopen it first."))


@transaction.atomic
def use_item(surgery, *, store, medicine, quantity, is_implant=False, serial_no="", actor=None):
    """Take something off the shelf and into the operation."""
    serial_no = (serial_no or "").strip()[:80]
    if is_implant and not serial_no:
        raise TheatreError(_("An implant needs its serial or lot number, in case it is recalled."))
    if is_implant and quantity != 1:
        raise TheatreError(_("Enter implants one at a time. Each has its own number."))
    with tenant_context(surgery.tenant):
        surgery = _lock(surgery)
        _items_open(surgery)
        taken = stock.take(
            store,
            medicine,
            quantity,
            kind=MoveKind.THEATRE,
            reference=surgery.number,
            actor=actor,
        )
        return [
            SurgeryItem.objects.create(
                tenant=surgery.tenant,
                surgery=surgery,
                store=store,
                medicine=medicine,
                batch=batch,
                quantity=units,
                unit_price=batch.sale_price,
                is_implant=is_implant,
                serial_no=serial_no,
                is_chargeable=is_implant or not surgery.procedure.includes_items,
                used_by=actor,
            )
            for batch, units in taken
        ]


@transaction.atomic
def put_item_back(item, *, quantity, actor=None):
    """Opened the box, did not need it. Back on the shelf and off the bill."""
    with tenant_context(item.tenant):
        _items_open(_lock(item.surgery))
        item = SurgeryItem.objects.select_for_update(of=("self",)).get(pk=item.pk)
        if item.put_back_of_id or quantity < 1 or quantity > item.left_to_put_back:
            raise TheatreError(_("Only %(left)d can go back.") % {"left": max(item.left_to_put_back, 0)})
        stock.move(
            item.store,
            item.batch,
            quantity,
            kind=MoveKind.THEATRE_RETURN,
            reference=item.surgery.number,
            actor=actor,
        )
        return SurgeryItem.objects.create(
            tenant=item.tenant,
            surgery=item.surgery,
            store=item.store,
            medicine=item.medicine,
            batch=item.batch,
            quantity=-quantity,
            unit_price=item.unit_price,
            is_implant=item.is_implant,
            serial_no=item.serial_no,
            is_chargeable=item.is_chargeable,
            put_back_of=item,
            used_by=actor,
        )


# --------------------------------------------------------------------- the note


@transaction.atomic
def save_note(surgery, *, actor=None, **fields):
    with tenant_context(surgery.tenant):
        note = OperationNote.objects.select_for_update(of=("self",)).filter(surgery=surgery).first()
        if note is None:
            raise TheatreError(_("The note is written after the operation."))
        if note.is_signed:
            raise TheatreError(_("The note is signed and cannot change."))
        for name, value in fields.items():
            setattr(note, name, value)
        note.full_clean(exclude=["tenant"])
        note.save()
        return note


@transaction.atomic
def sign_note(surgery, *, doctor, actor=None):
    """Lock it, and put the orders where the ward will see them."""
    with tenant_context(surgery.tenant):
        note = OperationNote.objects.select_for_update(of=("self",)).filter(surgery=surgery).first()
        if note is None:
            raise TheatreError(_("The note is written after the operation."))
        if note.is_signed:
            raise TheatreError(_("It is already signed."))
        if doctor is None:
            raise TheatreError(_("Only a doctor can sign an operation note."))
        team = {surgery.surgeon.user_id, *surgery.team.values_list("person_id", flat=True)}
        if doctor.user_id not in team:
            raise TheatreError(_("Only somebody who was there can sign it."))
        for name in ("done", "findings", "orders"):
            if not getattr(note, name).strip():
                label = OperationNote._meta.get_field(name).verbose_name
                raise TheatreError(_("Fill in: %(field)s.") % {"field": label})
        note.sign_as(doctor, actor)
        note.save()
        if surgery.admission.is_in_house:
            WardRound.objects.create(
                tenant=surgery.tenant,
                admission=surgery.admission,
                doctor=doctor,
                note=f"{_('After')} {surgery.title} ({surgery.number}).\n{note.done}",
                plan=note.orders,
                is_chargeable=False,
                written_by=actor,
            )
        return note


# ------------------------------------------------------------------- the diary


def day_plan(branch, day):
    """Each theatre's day as percentages across the page, for the timeline."""
    zone = timezone.get_current_timezone()
    midnight = timezone.make_aware(datetime.combine(day, time.min), zone)
    tomorrow = timezone.make_aware(datetime.combine(day + timedelta(days=1), time.min), zone)
    theatres = Theatre.objects.active()
    if branch is not None:
        theatres = theatres.filter(branch=branch)
    theatres = list(theatres.select_related("branch"))
    cases = list(
        Surgery.objects.exclude(status=SurgeryStatus.CANCELLED)
        .filter(theatre__in=theatres)
        .overlapping(midnight, tomorrow)
        .select_related("patient", "procedure", "surgeon__user", "theatre")
        .order_by("starts_at")
    )
    one_hour = timedelta(hours=1)
    spans = []
    for case in cases:
        begin = max(case.started_at or case.starts_at, midnight)
        finish_at = min(max(case.busy_until, begin + timedelta(minutes=15)), tomorrow)
        spans.append((case, (begin - midnight) / one_hour, (finish_at - midnight) / one_hour))
    first = min([7, *[int(begin) for _case, begin, _end in spans]])
    last = max([21, *[-(-end // 1) for _case, _begin, end in spans]])
    width = last - first

    rows = []
    for theatre in theatres:
        blocks = [
            {
                "case": case,
                "left": round((begin - first) / width * 100, 2),
                "width": round((end - begin) / width * 100, 2),
            }
            for case, begin, end in spans
            if case.theatre_id == theatre.pk
        ]
        rows.append({"theatre": theatre, "blocks": blocks})
    hours = [
        {"label": f"{hour % 24:02d}:00", "value": hour, "left": round((hour - first) / width * 100, 2)}
        for hour in range(int(first), int(last))
    ]
    now = timezone.now()
    at = round(((now - midnight).total_seconds() / 3600 - first) / width * 100, 2)
    return {
        "rows": rows,
        "hours": hours,
        "now": at if 0 <= at <= 100 else None,
        "step": round(100 / width, 4),
    }
