"""What patients have had and nobody has billed yet.

Every department keeps its own record of what it did and what it cost on the day. This
reads those records; it copies nothing until somebody puts it on a bill. That is what
lets a cancelled test drop out by itself, and why nobody has to remember to "send it to
billing".

Work done during a stay is not here. It goes on the stay's own bill, through
`apps.ipd.billing`, and the two use the same keys so neither can charge for the other's.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.ambulance.models import Trip
from apps.appointments.models import Appointment, AppointmentStatus
from apps.bloodbank.models import BloodIssue
from apps.emergency.models import EmergencyVisit
from apps.ipd.models import Admission, AdmissionStatus, IpdCharge
from apps.lab.models import LabOrderItem, OrderStatus
from apps.masters.models import PaymentKind
from apps.pharmacy.models import Sale
from apps.radiology.models import ImagingStudy, StudyStatus
from apps.theatre.models import Surgery

from .models import BillLine, LineKind, WaivedCharge, money


class BillingError(ValidationError):
    """A refusal somebody at the counter can act on."""


@dataclass
class Charge:
    """Something that could go on a bill."""

    key: str
    patient_id: int
    kind: str
    description: str
    charged_on: date
    unit_price: Decimal
    quantity: int = 1
    service: object = None
    doctor: object = None
    referrer: object = None
    #: Things that only make sense together: a sale and what came back from it.
    group: str = ""

    @property
    def amount(self):
        return money(self.unit_price * self.quantity)

    @property
    def kind_label(self):
        return LineKind(self.kind).label


def _day(moment):
    return timezone.localtime(moment).date()


def _stays(patients):
    """When each of them was in a bed, so ward work is left to the ward's bill."""
    found = defaultdict(list)
    rows = Admission.objects.filter(patient__in=patients).exclude(status=AdmissionStatus.CANCELLED)
    for row in rows.values_list("patient_id", "admitted_at", "bill_finalised_at", "discharged_at"):
        patient, start, closed, left = row
        # A test ordered after the bill was closed is on no bill, so it is ours.
        found[patient].append((start, closed or left or timezone.now()))
    return found


def unbilled(patients, *, since=None):
    """{patient id: [Charge]} for everything these patients owe and no bill mentions."""
    patients = list(patients)
    stays = _stays(patients)

    def on_the_ward(patient_id, moment):
        return any(start <= moment <= end for start, end in stays[patient_id])

    found = [
        charge
        for source in (
            _appointments,
            _emergency,
            _laboratory,
            _imaging,
            _day_surgery,
            _pharmacy,
            _blood,
            _ambulance,
        )
        for charge in source(patients, since, on_the_ward)
    ]
    keys = [charge.key for charge in found]
    done = set(
        BillLine.objects.standing().filter(source_key__in=keys).values_list("source_key", flat=True)
    ) | set(WaivedCharge.objects.filter(source_key__in=keys).values_list("source_key", flat=True))
    by_patient = defaultdict(list)
    for charge in found:
        if charge.key not in done:
            by_patient[charge.patient_id].append(charge)
    for rows in by_patient.values():
        rows.sort(key=lambda charge: charge.charged_on)
    return by_patient


def unbilled_for(patient):
    return unbilled([patient.pk])[patient.pk]


def _since(queryset, field, since):
    return queryset.filter(**{f"{field}__gte": since}) if since else queryset


def _appointments(patients, since, _on_the_ward):
    """The fee that was quoted when it was booked, from the moment the day comes."""
    rows = (
        Appointment.objects.filter(patient__in=patients, fee__gt=0, start_at__date__lte=timezone.localdate())
        .exclude(status__in=[AppointmentStatus.CANCELLED, AppointmentStatus.NO_SHOW])
        .select_related("doctor__user")
    )
    for row in _since(rows, "start_at", since):
        yield Charge(
            key=f"appt:{row.pk}",
            patient_id=row.patient_id,
            kind=LineKind.CONSULTATION,
            description=f"{row.get_visit_kind_display()}, {row.doctor.display_name}",
            charged_on=_day(row.start_at),
            unit_price=row.fee,
            doctor=row.doctor,
        )


def _emergency(patients, since, _on_the_ward):
    rows = EmergencyVisit.objects.filter(patient__in=patients, fee__gt=0).select_related("doctor__user")
    for row in _since(rows, "arrived_at", since):
        yield Charge(
            key=f"er:{row.pk}",
            patient_id=row.patient_id,
            kind=LineKind.EMERGENCY,
            description=f"{_('Emergency')}, {row.doctor.display_name} ({row.number})",
            charged_on=_day(row.arrived_at),
            unit_price=row.fee,
            doctor=row.doctor,
        )


def _laboratory(patients, since, on_the_ward):
    rows = (
        LabOrderItem.objects.filter(order__patient__in=patients, is_cancelled=False)
        .exclude(order__status=OrderStatus.CANCELLED)
        .select_related("test__service", "order__doctor__user")
    )
    for row in _since(rows, "order__ordered_at", since):
        order = row.order
        if on_the_ward(order.patient_id, order.ordered_at):
            continue
        yield Charge(
            key=f"lab:{row.pk}",
            patient_id=order.patient_id,
            kind=LineKind.LAB,
            description=f"{row.test.name} ({order.number})",
            charged_on=_day(order.ordered_at),
            unit_price=row.price,
            service=row.test.service,
            referrer=order.doctor,
        )


def _imaging(patients, since, on_the_ward):
    rows = (
        ImagingStudy.objects.filter(patient__in=patients)
        .exclude(status=StudyStatus.CANCELLED)
        .select_related("procedure__service", "doctor__user")
    )
    for row in _since(rows, "ordered_at", since):
        if on_the_ward(row.patient_id, row.ordered_at):
            continue
        yield Charge(
            key=f"img:{row.pk}",
            patient_id=row.patient_id,
            kind=LineKind.IMAGING,
            description=f"{row.procedure.name} ({row.number})",
            charged_on=_day(row.ordered_at),
            unit_price=row.price,
            service=row.procedure.service,
            referrer=row.doctor,
        )


def _day_surgery(patients, since, _on_the_ward):
    """Operations on somebody who was never admitted."""
    rows = (
        Surgery.objects.done()
        .filter(patient__in=patients, admission__isnull=True)
        .select_related("procedure__service", "surgeon__user")
        .prefetch_related("items__medicine")
    )
    for row in _since(rows, "started_at", since):
        common = {
            "patient_id": row.patient_id,
            "kind": LineKind.THEATRE,
            "charged_on": _day(row.started_at),
            "group": row.number,
        }
        yield Charge(
            key=f"ot:{row.pk}",
            description=f"{row.title} ({row.number})",
            unit_price=row.price,
            service=row.procedure.service,
            doctor=row.surgeon,
            **common,
        )
        for item in row.items.all():
            if item.is_chargeable:
                name = item.medicine.label
                if item.quantity < 0:
                    name = _("Not used: %(item)s") % {"item": name}
                yield Charge(
                    key=f"otitem:{item.pk}",
                    description=f"{name} ({row.number})",
                    quantity=abs(item.quantity),
                    unit_price=item.unit_price if item.quantity > 0 else -item.unit_price,
                    **common,
                )


def _pharmacy(patients, since, _on_the_ward):
    """Only what was taken on account. Anything else was paid for at the till."""
    rows = Sale.objects.filter(
        patient__in=patients, admission__isnull=True, mode__kind=PaymentKind.CREDIT
    ).prefetch_related("lines__medicine", "lines__returns__sale_return")
    for sale in _since(rows, "sold_at", since):
        common = {"patient_id": sale.patient_id, "kind": LineKind.PHARMACY, "group": sale.number}
        for line in sale.lines.all():
            yield Charge(
                key=f"rx:{line.pk}",
                description=f"{line.medicine} ({sale.number})",
                charged_on=_day(sale.sold_at),
                quantity=line.quantity,
                unit_price=line.unit_price,
                **common,
            )
        for back in sale.returns.all():
            if back.refund and not back.credited_to_bill:
                yield Charge(
                    key=f"rxback:{back.pk}s",
                    description=f"{_('Medicines returned')} ({back.number})",
                    charged_on=_day(back.returned_at),
                    unit_price=-back.refund,
                    **common,
                )
        if sale.discount:
            yield Charge(
                key=f"rxdisc:{sale.pk}",
                description=f"{_('Discount at the pharmacy')} ({sale.number})",
                charged_on=_day(sale.sold_at),
                unit_price=-sale.discount,
                **common,
            )


def _blood(patients, since, on_the_ward):
    """Every bag that was issued and not brought back."""
    rows = (
        BloodIssue.objects.standing()
        .filter(request__patient__in=patients, charge__gt=0)
        .select_related("request", "unit__component")
    )
    for row in _since(rows, "issued_at", since):
        patient = row.request.patient_id
        if on_the_ward(patient, row.issued_at):
            continue
        yield Charge(
            key=f"blood:{row.pk}",
            patient_id=patient,
            kind=LineKind.BLOOD,
            description=f"{row.unit} ({row.number})",
            charged_on=_day(row.issued_at),
            unit_price=row.charge,
        )


def _ambulance(patients, since, on_the_ward):
    """Once it is back and somebody has said who the patient was."""
    rows = list(_since(Trip.objects.done().filter(patient__in=patients, charge__gt=0), "back_at", since))
    keys = [f"trip:{row.pk}" for row in rows]
    posted = set(IpdCharge.objects.filter(source_key__in=keys).values_list("source_key", flat=True))
    staying = set(
        Admission.objects.in_house()
        .filter(patient__in=patients, bill_finalised_at__isnull=True)
        .values_list("patient_id", flat=True)
    )
    for row in rows:
        # Somebody may only have said who the patient was after their stay's bill was
        # closed. Then it is on no bill, so it is ours.
        theirs = row.patient_id in staying or f"trip:{row.pk}" in posted
        if theirs and on_the_ward(row.patient_id, row.back_at):
            continue
        yield Charge(
            key=f"trip:{row.pk}",
            patient_id=row.patient_id,
            kind=LineKind.AMBULANCE,
            description=f"{row.get_kind_display()} ({row.number})",
            charged_on=_day(row.back_at),
            unit_price=row.charge,
        )


def waiting_to_pay(*, branch=None, days=1, limit=40):
    """Who has been through the hospital lately and not been billed, newest first.

    This is the front desk's list. Going back further than a day or two would fill it
    with people who have gone home; their charges are still on their own page.
    """
    since = timezone.now() - timedelta(days=days)
    here = {"branch": branch} if branch else {}
    at_order = {"order__branch": branch} if branch else {}
    people = set()
    for rows, field in (
        (Appointment.objects.filter(start_at__gte=since, checked_in_at__isnull=False, **here), "patient"),
        (EmergencyVisit.objects.filter(arrived_at__gte=since, fee__gt=0, **here), "patient"),
        (LabOrderItem.objects.filter(order__ordered_at__gte=since, **at_order), "order__patient"),
        (ImagingStudy.objects.filter(ordered_at__gte=since, **here), "patient"),
        (Surgery.objects.filter(started_at__gte=since, admission__isnull=True, **here), "patient"),
        (
            Sale.objects.filter(sold_at__gte=since, mode__kind=PaymentKind.CREDIT, patient__isnull=False),
            "patient",
        ),
        (
            BloodIssue.objects.standing().filter(
                issued_at__gte=since, **({"request__branch": branch} if branch else {})
            ),
            "request__patient",
        ),
        (Trip.objects.done().filter(back_at__gte=since, patient__isnull=False, **here), "patient"),
    ):
        people.update(rows.values_list(field, flat=True).distinct())
    found = unbilled(people, since=since)
    owing = [
        {"patient_id": patient, "charges": rows, "total": money(sum(row.amount for row in rows))}
        for patient, rows in found.items()
    ]
    owing = [row for row in owing if row["total"] > 0]
    owing.sort(key=lambda row: max(charge.charged_on for charge in row["charges"]), reverse=True)
    return owing[:limit]


def cancelled_sources(keys):
    """Which of these were called off by the department after they had been billed."""
    tests, scans, visits, bags = set(), set(), set(), set()
    for key in keys:
        head, _sep, tail = key.partition(":")
        if tail.isdigit():
            {"lab": tests, "img": scans, "appt": visits, "blood": bags}.get(head, set()).add(int(tail))
    gone = set()
    for row in LabOrderItem.objects.filter(pk__in=tests).select_related("order"):
        if row.is_cancelled or row.order.status == OrderStatus.CANCELLED:
            gone.add(f"lab:{row.pk}")
    off = ImagingStudy.objects.filter(pk__in=scans, status=StudyStatus.CANCELLED)
    gone |= {f"img:{pk}" for pk in off.values_list("pk", flat=True)}
    back = BloodIssue.objects.filter(pk__in=bags, returned_at__isnull=False)
    gone |= {f"blood:{pk}" for pk in back.values_list("pk", flat=True)}
    missed = [AppointmentStatus.CANCELLED, AppointmentStatus.NO_SHOW]
    off = Appointment.objects.filter(pk__in=visits, status__in=missed)
    return gone | {f"appt:{pk}" for pk in off.values_list("pk", flat=True)}
