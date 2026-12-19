"""What a stay costs, posted day by day.

How a day is counted: **one charge for each midnight the patient is here**, at the rate
of the bed they were in at that midnight. Admitted on Monday and gone on Thursday is
three days. Somebody who comes and goes inside one date is charged for that one date.
Moving from a cabin to the ICU in the afternoon charges the ICU for that day, because
that is where they were when the day closed.

Nothing here is posted by remembering to. `post_charges` works out every line that
ought to exist and adds the missing ones, so it can be run nightly, run twice, missed
for a week and then run once, and the bill comes out the same.

This is the charge side only. Closing the bill copies it to `apps.billing`, where the
discount, the insurer and the money are. They come back here as one fact: cleared, or not.
"""

from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries

from .models import Admission, AdmissionStatus, ChargeKind, IpdCharge, Outcome
from .services import IpdError, lock_admission


def _local_date(moment):
    return timezone.localtime(moment).date()


def chargeable_days(admission, *, until, final=False):
    """The dates a bed is owed for. `final` is what makes a same-day stay cost one day."""
    first, last = _local_date(admission.admitted_at), _local_date(until)
    days = [first + timedelta(days=n) for n in range((last - first).days)]
    return days or ([first] if final else [])


def bed_at_close_of(stays, day):
    """Where they were at midnight at the end of `day`, or the last place they were."""
    midnight = timezone.make_aware(
        datetime.combine(day + timedelta(days=1), time.min), timezone.get_current_timezone()
    )
    there = [stay for stay in stays if stay.started_at < midnight]
    return there[-1].bed if there else (stays[0].bed if stays else None)


@transaction.atomic
def post_charges(admission, *, actor=None, until=None, final=False):
    """Add every charge this stay has earned and does not yet have. Returns how many."""
    with tenant_context(admission.tenant):
        admission = lock_admission(admission)
        if admission.is_bill_closed or admission.status == AdmissionStatus.CANCELLED:
            return 0
        until = until or admission.discharged_at or timezone.now()
        wanted = [
            *_accommodation(admission, until, final),
            *_visits(admission, until),
            *_laboratory(admission, until),
            *_imaging(admission, until),
            *_pharmacy(admission),
            *_theatre(admission),
            *_blood(admission, until),
            *_ambulance(admission, until),
        ]
        have = set(admission.charges.exclude(source_key="").values_list("source_key", flat=True))
        missing = [line for line in wanted if line["source_key"] not in have]
        for line in missing:
            IpdCharge.objects.create(tenant=admission.tenant, admission=admission, posted_by=actor, **line)
        _drop_cancelled(admission)
        return len(missing)


def _accommodation(admission, until, final):
    stays = list(
        admission.stays.select_related(
            "bed__room__ward", "bed__bed_type__service", "bed__bed_type__nursing_service"
        )
    )
    for day in chargeable_days(admission, until=until, final=final):
        bed = bed_at_close_of(stays, day)
        if bed is None:
            continue
        kind = bed.bed_type
        yield {
            "kind": ChargeKind.BED,
            "service": kind.service,
            "description": f"{kind.name}, {bed}"[:200],
            "charged_on": day,
            # The price on that day, so a rise in the middle of a stay applies from
            # the day it took effect and not to the nights before it.
            "unit_price": kind.daily_rate(branch=admission.branch, on=day),
            "source_key": f"bed:{day}",
        }
        if kind.nursing_service_id:
            yield {
                "kind": ChargeKind.NURSING,
                "service": kind.nursing_service,
                "description": kind.nursing_service.name[:200],
                "charged_on": day,
                "unit_price": kind.nursing_service.price_for(branch=admission.branch, on=day),
                "source_key": f"nursing:{day}",
            }


def _visits(admission, until):
    """One fee for each doctor for each day they actually came and wrote something."""
    seen = set()
    rounds = admission.rounds.filter(is_chargeable=True, seen_at__lte=until).select_related("doctor__user")
    for entry in rounds.order_by("seen_at"):
        day = _local_date(entry.seen_at)
        key = f"visit:{entry.doctor_id}:{day}"
        if key in seen or not entry.doctor.ward_visit_fee:
            continue
        seen.add(key)
        yield {
            "kind": ChargeKind.VISIT,
            "doctor": entry.doctor,
            "description": str(_("Visit by %(name)s") % {"name": entry.doctor.display_name})[:200],
            "charged_on": day,
            "unit_price": entry.doctor.ward_visit_fee,
            "source_key": key,
        }


def _laboratory(admission, until):
    """Lab work ordered while they were in. Priced when it was ordered, by the lab."""
    from apps.lab.models import LabOrderItem, OrderStatus

    items = (
        LabOrderItem.objects.filter(
            order__patient=admission.patient,
            order__ordered_at__gte=admission.admitted_at,
            order__ordered_at__lte=until,
        )
        .exclude(order__status=OrderStatus.CANCELLED)
        .select_related("test__service", "order__doctor")
    )
    for item in items:
        yield {
            "kind": ChargeKind.LAB,
            "service": item.test.service,
            "referrer": item.order.doctor,
            "description": f"{item.test.name} ({item.order.number})"[:200],
            "charged_on": _local_date(item.order.ordered_at),
            "unit_price": item.price,
            "source_key": f"lab:{item.pk}",
        }


def _imaging(admission, until):
    from apps.radiology.models import ImagingStudy, StudyStatus

    studies = (
        ImagingStudy.objects.filter(
            patient=admission.patient, ordered_at__gte=admission.admitted_at, ordered_at__lte=until
        )
        .exclude(status=StudyStatus.CANCELLED)
        .select_related("procedure__service", "doctor")
    )
    for study in studies:
        yield {
            "kind": ChargeKind.IMAGING,
            "service": study.procedure.service,
            "referrer": study.doctor,
            "description": f"{study.procedure.name} ({study.number})"[:200],
            "charged_on": _local_date(study.ordered_at),
            "unit_price": study.price,
            "source_key": f"img:{study.pk}",
        }


def _pharmacy(admission):
    """Medicines the pharmacy sent up, and a credit for any that came back.

    A return is a line of its own with the price below nought, so the bill shows both
    what was given and what was returned.
    """
    for sale in admission.pharmacy_sales.prefetch_related("lines__medicine", "lines__returns__sale_return"):
        for line in sale.lines.all():
            yield {
                "kind": ChargeKind.PHARMACY,
                "description": f"{line.medicine} ({sale.number})"[:200],
                "charged_on": _local_date(sale.sold_at),
                "quantity": line.quantity,
                "unit_price": line.unit_price,
                "source_key": f"rx:{line.pk}",
            }
            for back in line.returns.all():
                returned = _("Returned: %(medicine)s") % {"medicine": line.medicine}
                yield {
                    "kind": ChargeKind.PHARMACY,
                    "description": f"{returned} ({back.sale_return.number})"[:200],
                    "charged_on": _local_date(back.sale_return.returned_at),
                    "quantity": back.quantity,
                    "unit_price": -line.unit_price,
                    "source_key": f"rxback:{back.pk}",
                }


def _theatre(admission):
    """Operations that were done, and what was used that the package does not include."""
    for surgery in admission.surgeries.done().select_related("procedure__service", "branch", "surgeon"):
        day = _local_date(surgery.started_at)
        yield {
            "kind": ChargeKind.THEATRE,
            "service": surgery.procedure.service,
            "doctor": surgery.surgeon,
            "description": f"{surgery.title} ({surgery.number})"[:200],
            "charged_on": day,
            "unit_price": surgery.price,
            "source_key": f"ot:{surgery.pk}",
        }
        for item in surgery.items.select_related("medicine"):
            if item.is_chargeable:
                name = item.medicine.label
                if item.quantity < 0:
                    name = _("Not used: %(item)s") % {"item": name}
                yield {
                    "kind": ChargeKind.THEATRE,
                    "description": f"{name} ({surgery.number})"[:200],
                    "charged_on": day,
                    "quantity": abs(item.quantity),
                    "unit_price": item.unit_price if item.quantity > 0 else -item.unit_price,
                    "source_key": f"otitem:{item.pk}",
                }


def _blood(admission, until):
    from apps.bloodbank.models import BloodIssue

    rows = BloodIssue.objects.standing().filter(
        request__patient=admission.patient,
        charge__gt=0,
        issued_at__gte=admission.admitted_at,
        issued_at__lte=until,
    )
    for row in rows.select_related("unit__component"):
        yield {
            "kind": ChargeKind.BLOOD,
            "description": f"{row.unit} ({row.number})"[:200],
            "charged_on": _local_date(row.issued_at),
            "unit_price": row.charge,
            "source_key": f"blood:{row.pk}",
        }


def _ambulance(admission, until):
    """Trips that ended during the stay: to another hospital for a scan, and back."""
    from apps.ambulance.models import Trip

    rows = Trip.objects.done().filter(
        patient=admission.patient,
        charge__gt=0,
        back_at__gte=admission.admitted_at,
        back_at__lte=until,
    )
    for row in rows:
        yield {
            "kind": ChargeKind.AMBULANCE,
            "description": f"{row.get_kind_display()} ({row.number})"[:200],
            "charged_on": _local_date(row.back_at),
            "unit_price": row.charge,
            "source_key": f"trip:{row.pk}",
        }


def _drop_cancelled(admission):
    """Strike out what was cancelled, or brought back, after it had been charged."""
    from apps.bloodbank.models import BloodIssue
    from apps.lab.models import LabOrderItem, OrderStatus
    from apps.radiology.models import ImagingStudy, StudyStatus

    gone = {
        f"lab:{pk}"
        for pk in LabOrderItem.objects.filter(
            order__patient=admission.patient, order__status=OrderStatus.CANCELLED
        ).values_list("pk", flat=True)
    } | {
        f"img:{pk}"
        for pk in ImagingStudy.objects.filter(
            patient=admission.patient, status=StudyStatus.CANCELLED
        ).values_list("pk", flat=True)
    }
    gone |= {
        f"blood:{pk}"
        for pk in BloodIssue.objects.filter(
            request__patient=admission.patient, returned_at__isnull=False
        ).values_list("pk", flat=True)
    }
    if gone:
        admission.charges.standing().filter(source_key__in=gone).update(
            voided_at=timezone.now(), void_reason=_("Cancelled by the department")
        )


# --------------------------------------------------------------------- by hand


@transaction.atomic
def add_charge(admission, *, service, quantity=1, note="", charged_on=None, doctor=None, actor=None):
    """Something from the price list: a dressing, oxygen, an ambulance."""
    with tenant_context(admission.tenant):
        admission = lock_admission(admission)
        _require_open_bill(admission)
        if not admission.is_in_house:
            raise IpdError(_("They are no longer in the hospital."))
        charged_on = charged_on or timezone.localdate()
        if not _local_date(admission.admitted_at) <= charged_on <= timezone.localdate():
            raise IpdError(_("That date is outside this stay."))
        charge = IpdCharge(
            tenant=admission.tenant,
            admission=admission,
            kind=ChargeKind.SERVICE,
            service=service,
            doctor=doctor,
            description=(f"{service.name}, {note.strip()}" if note.strip() else service.name)[:200],
            charged_on=charged_on,
            quantity=quantity,
            unit_price=service.price_for(branch=admission.branch, on=charged_on),
            posted_by=actor,
        )
        charge.full_clean(exclude=["tenant", "amount"])
        charge.save()
        return charge


@transaction.atomic
def void_charge(charge, *, reason, actor=None):
    """Strike a line out. It stays on the running bill, crossed through, with the reason."""
    if not (reason or "").strip():
        raise IpdError(_("Say why this charge is being struck out."))
    with tenant_context(charge.tenant):
        _require_open_bill(lock_admission(charge.admission))
        if charge.voided_at:
            raise IpdError(_("That charge is already struck out."))
        charge.voided_at = timezone.now()
        charge.voided_by = actor
        charge.void_reason = reason.strip()[:200]
        charge.save(update_fields=["voided_at", "voided_by", "void_reason", "amount", "updated_at"])
        return charge


def _require_open_bill(admission):
    if admission.is_bill_closed:
        raise IpdError(_("The bill is closed. Reopen it first."))


def total(admission):
    # Quantized because SQLite adds decimals up as floats and hands back 3100.
    added = admission.charges.standing().aggregate(total=Sum("amount"))["total"] or Decimal(0)
    return Decimal(added).quantize(Decimal("0.01"))


def summary(admission):
    """The standing charges, grouped the way the bill prints them."""
    groups = {
        kind: {"label": label, "lines": [], "total": Decimal("0.00")} for kind, label in ChargeKind.choices
    }
    for charge in admission.charges.standing().select_related("service"):
        groups[charge.kind]["lines"].append(charge)
        groups[charge.kind]["total"] += charge.amount
    return [group for group in groups.values() if group["lines"]]


# ------------------------------------------------------------- closing and clearing


@transaction.atomic
def finalise_bill(admission, *, actor=None):
    """Post whatever is still missing, take a bill number, and close it to changes.

    What has to be paid is then on a `billing.Bill` with the same number.
    """
    from apps.billing import ledger

    with tenant_context(admission.tenant):
        admission = lock_admission(admission)
        if admission.status != AdmissionStatus.LEAVING:
            raise IpdError(_("A doctor has to order the discharge before the bill is closed."))
        _require_open_bill(admission)
        post_charges(admission, actor=actor, final=True)
        if not admission.bill_number:
            admission.bill_number = DocumentSeries.take(
                "ipd_bill", tenant=admission.tenant, branch=admission.branch
            )
        admission.bill_total = total(admission)
        admission.bill_finalised_at = timezone.now()
        admission.bill_finalised_by = actor
        admission.save(
            update_fields=[
                "bill_number",
                "bill_total",
                "bill_finalised_at",
                "bill_finalised_by",
                "updated_at",
            ]
        )
        ledger.bill_for_stay(admission, actor=actor)
        return admission


@transaction.atomic
def reopen_bill(admission, *, actor=None):
    """Open a closed bill again. The number is kept: it is the same bill, corrected."""
    from apps.billing import ledger

    with tenant_context(admission.tenant):
        admission = lock_admission(admission)
        if admission.status != AdmissionStatus.LEAVING or not admission.is_bill_closed:
            raise IpdError(_("Only a closed bill, for somebody still here, can be reopened."))
        ledger.reopen_stay(admission)
        admission.bill_finalised_at = None
        admission.bill_finalised_by = None
        admission.bill_total = None
        # Whatever was settled was settled against the old total.
        admission.bill_cleared_at = None
        admission.bill_cleared_by = None
        admission.bill_note = ""
        admission.save(
            update_fields=[
                "bill_finalised_at",
                "bill_finalised_by",
                "bill_total",
                "bill_cleared_at",
                "bill_cleared_by",
                "bill_note",
                "updated_at",
            ]
        )
        return admission


@transaction.atomic
def clear_bill(admission, *, note, actor=None):
    """Accounts say they may go, owing money or not. The note says why.

    Nobody needs this when the bill is paid in full: that clears it by itself. This is
    for letting somebody go with a debt, and the note is who agreed to it.
    """
    from apps.billing import ledger

    if not (note or "").strip():
        raise IpdError(_("Write why they may go: who is paying, or who agreed to it."))
    with tenant_context(admission.tenant):
        admission = lock_admission(admission)
        if not admission.is_bill_closed:
            raise IpdError(_("Close the bill before clearing it."))
        if admission.bill_cleared_at:
            raise IpdError(_("That bill is already cleared."))
        bill = ledger.stay_bill(admission)
        if bill is not None:
            # Nobody leaves on a draft. Whatever they still owe is a debt from here on.
            ledger.issue(bill, actor=actor)
            admission = lock_admission(admission)
        admission.bill_cleared_at = timezone.now()
        admission.bill_cleared_by = actor
        admission.bill_note = note.strip()[:200]
        admission.save(update_fields=["bill_cleared_at", "bill_cleared_by", "bill_note", "updated_at"])
        return admission


def post_for_tenant(tenant):
    """Last night's charges for everybody in the house. Returns (stays, lines)."""
    with tenant_context(tenant):
        stays = lines = 0
        for admission in Admission.objects.in_house().filter(bill_finalised_at__isnull=True):
            stays += 1
            lines += post_charges(admission)
        return stays, lines


def needs_clearance(admission):
    """Somebody who walked out cannot be stopped at the gate for an unpaid bill."""
    return admission.outcome != Outcome.ABSCONDED
