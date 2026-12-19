"""The laboratory workflow: who may do what to an order, and when.

The order of the steps is the safety property. A result that reaches a doctor before
a pathologist has looked at it is the worst thing a lab system can do, so the
transitions are enforced here, in one place, rather than trusted to whichever screen
happens to be driving.
"""

import secrets
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.events import announce
from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries

from .models import (
    LabOrder,
    LabOrderItem,
    LabResult,
    LabResultHistory,
    OrderStatus,
    Sample,
    Urgency,
)


class LabError(ValidationError):
    """A refusal somebody at the bench can act on."""


def place_order(
    *,
    tenant,
    patient,
    branch,
    tests,
    doctor=None,
    consultation=None,
    actor=None,
    urgency=Urgency.ROUTINE,
    clinical_note="",
    referred_by="",
    packages=(),
):
    """Take an order for one or more tests.

    Prices are read from the service catalogue *now* and copied onto the lines, for
    the same reason an appointment copies the consultation fee: a price list revised
    next month must not rewrite a bill somebody already paid.
    """
    tests = list(tests)
    for package in packages:
        tests.extend(package.tests.all())
    unique = {test.pk: test for test in tests}
    if not unique:
        raise LabError(_("An order needs at least one test."))

    with tenant_context(tenant), transaction.atomic():
        order = LabOrder(
            tenant=tenant,
            patient=patient,
            branch=branch,
            doctor=doctor,
            consultation=consultation,
            urgency=urgency,
            clinical_note=clinical_note,
            referred_by=referred_by,
            ordered_by=actor,
            ordered_at=timezone.now(),
            verify_token=secrets.token_urlsafe(16)[:32],
        )
        order.number = DocumentSeries.take("lab_order", tenant=tenant, branch=branch)
        order.save()

        for test in unique.values():
            LabOrderItem.objects.create(tenant=tenant, order=order, test=test, price=_price_for(test, branch))
        order.due_at = order.compute_due_at()
        order.save(update_fields=["due_at", "updated_at"])
        return order


def _price_for(test, branch):
    """What this test costs today, from the one place prices live."""
    if test.service_id is None:
        return Decimal("0")
    try:
        return test.service.price_for(branch)
    except Exception:
        # A missing price must not stop a sample being taken. Billing can chase it.
        return Decimal("0")


def order_from_investigations(consultation, investigations, *, actor=None, urgency=None):
    """Turn what a doctor asked for into a real lab order.

    Only investigations that name a catalogue test can become one; "old notes from
    Square Hospital" is a request to a human being, not to the laboratory.
    """
    with_tests = [i for i in investigations if i.lab_test_id and i.lab_order_id is None]
    if not with_tests:
        raise LabError(_("None of those are tests the laboratory offers."))

    order = place_order(
        tenant=consultation.tenant,
        patient=consultation.patient,
        branch=consultation.branch,
        doctor=consultation.doctor,
        consultation=consultation,
        tests=[i.lab_test for i in with_tests],
        actor=actor,
        urgency=urgency or _urgency_of(with_tests),
        clinical_note=consultation.summary_line or consultation.chief_complaint[:400],
    )
    for investigation in with_tests:
        investigation.lab_order = order
        investigation.status = "sent"
        investigation.save(update_fields=["lab_order", "status", "updated_at"])
    return order


def _urgency_of(investigations):
    """The most urgent wins: one STAT line makes the whole draw urgent."""
    wanted = {i.urgency for i in investigations}
    if "stat" in wanted:
        return Urgency.STAT
    if "urgent" in wanted:
        return Urgency.URGENT
    return Urgency.ROUTINE


def collect_sample(order, *, actor=None, specimen=None, container="", barcode=None):
    """Record that the tube exists. This is when the turnaround clock starts."""
    if order.status not in (OrderStatus.ORDERED, OrderStatus.COLLECTED):
        raise LabError(_("That order is past collection."))

    with tenant_context(order.tenant), transaction.atomic():
        specimen = specimen or (order.items.first().test.specimen if order.items.exists() else "blood")
        sample = Sample.objects.create(
            tenant=order.tenant,
            order=order,
            barcode=barcode or next_barcode(order),
            specimen=specimen,
            container=container,
            collected_at=timezone.now(),
            collected_by=actor,
        )
        if order.status == OrderStatus.ORDERED:
            order.status = OrderStatus.COLLECTED
            order.collected_at = sample.collected_at
            order.collected_by = actor
            order.due_at = order.compute_due_at()
            order.save(update_fields=["status", "collected_at", "collected_by", "due_at", "updated_at"])
        return sample


def next_barcode(order):
    """A barcode nobody has to type. Short enough to read out over a bench."""
    return DocumentSeries.take("lab_sample", tenant=order.tenant, branch=order.branch)


def receive_sample(sample, *, actor=None):
    with tenant_context(sample.tenant):
        sample.received_at = timezone.now()
        sample.save(update_fields=["received_at", "updated_at"])
        order = sample.order
        if order.status == OrderStatus.COLLECTED:
            order.status = OrderStatus.IN_PROCESS
            order.save(update_fields=["status", "updated_at"])
        return sample


def reject_sample(sample, *, reason, actor=None):
    """A haemolysed tube is not a result. Say so loudly and send for another."""
    if not (reason or "").strip():
        raise LabError(_("Say why the sample was rejected."))
    if sample.order.status in (OrderStatus.RELEASED, OrderStatus.CANCELLED):
        raise LabError(_("That report has already gone out. Amend the result instead."))
    with tenant_context(sample.tenant), transaction.atomic():
        sample.is_rejected = True
        sample.rejection_reason = reason.strip()[:200]
        sample.save(update_fields=["is_rejected", "rejection_reason", "updated_at"])
        order = sample.order
        # Anything read off this tube goes with it. Left behind, a haemolysed
        # potassium would be waiting on the screen when the new tube arrives.
        results = order.results.all()
        if order.samples.filter(is_rejected=False).exists():
            results = results.filter(test__specimen=sample.specimen)
        results.delete()
        order.results.update(verified_at=None, verified_by=None)
        # Back to "ordered": somebody has to go and draw it again.
        order.status = OrderStatus.ORDERED
        order.collected_at = None
        order.save(update_fields=["status", "collected_at", "updated_at"])
        return sample


def result_rows(order):
    """Every parameter this order needs a value for, with its range filled in.

    Built from the catalogue each time rather than stored on ordering, so a test
    that gains a parameter does not leave half-finished orders missing a row.
    """
    age = order.patient_age_years
    sex = getattr(order.patient, "gender", None)
    rows = []
    with tenant_context(order.tenant):
        existing = {r.parameter_id: r for r in order.results.all()}
        for item in order.items.select_related("test").filter(is_cancelled=False):
            for parameter in item.test.parameters.active().prefetch_related("ranges"):
                reference = parameter.range_for(sex=sex, age_years=age)
                rows.append(
                    {
                        "test": item.test,
                        "parameter": parameter,
                        "result": existing.get(parameter.pk),
                        "range": reference,
                        "printed": reference.printed if reference else "",
                    }
                )
    return rows


def enter_results(order, values, *, actor=None):
    """Save typed values. Entry only -- nothing here releases anything.

    `values` maps a parameter id to whatever was typed. The reference range in force
    is copied onto each result as it is saved, so an old report keeps meaning what
    it meant.
    """
    if order.status in (OrderStatus.RELEASED, OrderStatus.CANCELLED):
        raise LabError(_("That order is closed. Amend the result instead."))
    if order.status == OrderStatus.ORDERED:
        raise LabError(_("Collect a sample first: there is nothing to report on yet."))

    age = order.patient_age_years
    sex = getattr(order.patient, "gender", None)
    saved, changed = [], False
    with tenant_context(order.tenant), transaction.atomic():
        for item in order.items.select_related("test").filter(is_cancelled=False):
            for parameter in item.test.parameters.active().prefetch_related("ranges"):
                if parameter.is_heading:
                    continue
                if parameter.pk not in values and str(parameter.pk) not in values:
                    continue
                raw = values.get(parameter.pk, values.get(str(parameter.pk)))
                result = LabResult.objects.filter(order=order, parameter=parameter).first()
                if result is None:
                    # The screen posts every box. A blank one is a value still to
                    # come, not an empty result.
                    if not str(raw or "").strip():
                        continue
                    result = LabResult(tenant=order.tenant, order=order, parameter=parameter)
                changed = result.set_value(raw) or changed
                result.test = item.test
                result.unit = parameter.unit

                reference = parameter.range_for(sex=sex, age_years=age)
                if reference is not None:
                    result.range_printed = reference.printed
                    result.range_low = reference.low
                    result.range_high = reference.high
                    result.flag = reference.flag_for(result.value_numeric)
                else:
                    result.range_printed = ""
                    result.range_low = result.range_high = None
                    result.flag = ""

                result.entered_at = timezone.now()
                result.entered_by = actor
                result.save()
                saved.append(result)

        if changed and order.status == OrderStatus.VERIFIED:
            # The signature was for the old numbers. Somebody has to look again.
            order.results.update(verified_at=None, verified_by=None)
            order.status = OrderStatus.ENTERED
            order.save(update_fields=["status", "updated_at"])
        elif saved and order.status in (OrderStatus.COLLECTED, OrderStatus.IN_PROCESS):
            order.status = OrderStatus.ENTERED
            order.save(update_fields=["status", "updated_at"])
        return saved


def verify(order, *, actor=None):
    """A pathologist has looked at it. Still not visible to the patient.

    Verification and release are two acts because they answer two questions: "are
    these numbers right?" and "may this leave the laboratory?". Usually the same
    person does both, seconds apart, and that is fine -- what matters is that a
    result cannot reach a doctor without the first one having happened.
    """
    if order.status != OrderStatus.ENTERED:
        raise LabError(_("Only an order with results entered can be verified."))
    missing = [
        row
        for row in result_rows(order)
        if not row["parameter"].is_heading and (row["result"] is None or not row["result"].has_value)
    ]
    if missing:
        raise LabError(_("%(n)s parameter(s) have no value yet.") % {"n": len(missing)})

    with tenant_context(order.tenant), transaction.atomic():
        now = timezone.now()
        order.results.update(verified_at=now, verified_by=actor)
        order.status = OrderStatus.VERIFIED
        order.save(update_fields=["status", "updated_at"])
        return order


def release(order, *, actor=None):
    """Make the report real: the doctor can see it, the patient can collect it."""
    if order.status != OrderStatus.VERIFIED:
        raise LabError(_("Only a verified order can be released."))

    with tenant_context(order.tenant), transaction.atomic():
        order.status = OrderStatus.RELEASED
        order.released_at = timezone.now()
        order.released_by = actor
        if not order.verify_token:
            order.verify_token = secrets.token_urlsafe(16)[:32]
        order.save(update_fields=["status", "released_at", "released_by", "verify_token", "updated_at"])
        for investigation in order.investigations.all():
            investigation.status = "done"
            investigation.save(update_fields=["status", "updated_at"])
        announce("lab_released", order)
        return order


def amend_result(result, *, value, reason, actor=None):
    """Correct a released result, keeping what it said before.

    Somebody may have acted on the first number. The history row is not an audit
    nicety here; it is the only honest way to answer "what did we tell them?".
    """
    if not (reason or "").strip():
        raise LabError(_("Say why the result is being corrected."))

    with tenant_context(result.tenant), transaction.atomic():
        LabResultHistory.objects.create(
            tenant=result.tenant,
            result=result,
            value=result.display_value,
            flag=result.flag,
            changed_by=actor,
            reason=reason.strip()[:250],
        )
        result.previous_value = result.display_value
        result.set_value(value)
        result.recompute_flag()
        result.amended_at = timezone.now()
        result.amendment_reason = reason.strip()[:250]
        result.save()
        return result


def record_critical_call(result, *, told_to, actor=None):
    """Who was telephoned about a critical value, and when.

    A critical result nobody was told about is a near miss, and the only difference
    between a lab that catches those and one that does not is whether it writes
    this down.
    """
    with tenant_context(result.tenant):
        result.critical_told_to = (told_to or "")[:160]
        result.critical_told_at = timezone.now()
        result.save(update_fields=["critical_told_to", "critical_told_at", "updated_at"])
        return result


def cancel_order(order, *, reason, actor=None):
    if order.status == OrderStatus.RELEASED:
        raise LabError(_("A released report cannot be cancelled. Amend the result instead."))
    with tenant_context(order.tenant):
        order.status = OrderStatus.CANCELLED
        order.cancelled_reason = (reason or "")[:200]
        order.save(update_fields=["status", "cancelled_reason", "updated_at"])
        return order


def history_for(patient, parameter, *, limit=12):
    """This patient's past values for one parameter, oldest first.

    The comparison chart. A single creatinine means little; six of them over a year
    is the clinical picture.
    """
    rows = (
        LabResult.objects.filter(patient_order_released(), parameter=parameter, order__patient=patient)
        .select_related("order")
        .order_by("-order__released_at")[:limit]
    )
    return list(reversed(rows))


def patient_order_released():
    from django.db.models import Q

    return Q(order__status=OrderStatus.RELEASED)
