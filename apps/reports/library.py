"""Every report there is.

Where another module already works a figure out, it is asked for it. Nothing here has its own
idea of what a debt, a day's takings or an absence is.
"""

from collections import defaultdict
from dataclasses import replace
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext_lazy as _

from apps.appointments.models import Appointment, AppointmentStatus, VisitKind
from apps.billing import reports as billing
from apps.billing.models import Bill, BillLine, Claim, ClaimStatus, CommissionEntry, CreditNote, LineKind
from apps.core.numbered import money
from apps.emergency.models import Disposition, EmergencyVisit
from apps.emr.models import ConsultationDiagnosis
from apps.hrm.models import Employee
from apps.hrm.timekeeping import MonthSheet
from apps.ipd.models import Admission, AdmissionStatus, BedStay, Outcome
from apps.lab.models import LabOrder, LabSection
from apps.masters.models import Bed, Department
from apps.patients.models import Patient
from apps.pharmacy import reports as pharmacy
from apps.pharmacy.models import Sale, SaleReturn, StockLevel, Store
from apps.radiology.models import ImagingStudy, StudyStatus

from .kit import (
    ACTIVITY,
    DAY,
    MONEY,
    MONEY_GROUP,
    NUMBER,
    PERCENT,
    PHARMACY,
    REPORTS,
    STAFF,
    Chart,
    Column,
    Sheet,
    add_up,
    percent,
    report,
)

ACTIVITY_PERM = "reports.activity_reportschedule"
MONEY_PERM = "billing.report_bill"
PHARMACY_PERM = "pharmacy.report_sale"
STAFF_PERM = "hrm.report_employee"

#: How many bars a chart can carry and still be read.
MOST_BARS = 12


def _by_day(queryset, when, value=None):
    value = value or Count("pk")
    return {row["d"]: row["n"] for row in queryset.order_by().values(d=TruncDate(when)).annotate(n=value)}


def _days(period):
    return [date_format(day, "j M") for day in period.days]


def _bars(label, rows, name, key):
    top = [row for row in sorted(rows, key=lambda row: -(row[key] or 0)) if row[key]][:MOST_BARS]
    return Chart(label, [row[name] for row in top], [row[key] for row in top], "bar") if top else None


def _midnight(day):
    return timezone.make_aware(datetime.combine(day, time.min))


def _average(values):
    values = [value for value in values if value is not None]
    return round(Decimal(sum(values)) / len(values), 1) if values else None


# ------------------------------------------------------------------- the clinics


def visits_of(f):
    rows = Appointment.objects.filter(**f.within("start_at"), **f.here())
    if f.department:
        rows = rows.filter(department=f.department)
    if f.doctor:
        rows = rows.filter(doctor=f.doctor)
    return rows


SEEN = Q(status=AppointmentStatus.COMPLETED)
MISSED = Q(status=AppointmentStatus.NO_SHOW)
CANCELLED = Q(status=AppointmentStatus.CANCELLED)


@report(
    "visits",
    _("Clinic visits by day"),
    ACTIVITY,
    ACTIVITY_PERM,
    about=_("Booked, seen, missed and cancelled."),
    takes=("department", "doctor"),
)
def visits(f):
    found = {
        row["d"]: row
        for row in visits_of(f)
        .order_by()
        .values(d=TruncDate("start_at"))
        .annotate(
            booked=Count("pk"),
            seen=Count("pk", filter=SEEN),
            missed=Count("pk", filter=MISSED),
            cancelled=Count("pk", filter=CANCELLED),
        )
    }
    blank = {"booked": 0, "seen": 0, "missed": 0, "cancelled": 0}
    rows = [{**blank, **found.get(day, {}), "day": day} for day in f.period.days]
    return Sheet(
        [
            Column("day", _("Day"), DAY),
            Column("booked", _("Booked"), NUMBER),
            Column("seen", _("Seen"), NUMBER),
            Column("missed", _("Did not come"), NUMBER),
            Column("cancelled", _("Cancelled"), NUMBER),
        ],
        rows,
        add_up(rows, "booked", "seen", "missed", "cancelled"),
        Chart(_("Patients seen"), _days(f.period), [row["seen"] for row in rows]),
    )


@report(
    "doctors",
    _("Patients by doctor"),
    ACTIVITY,
    ACTIVITY_PERM,
    about=_("Who was seen by whom, and how long they waited."),
    takes=("department",),
)
def doctors(f):
    people = defaultdict(lambda: {"seen": 0, "new": 0, "again": 0, "missed": 0, "waits": []})
    for visit in visits_of(f).select_related("doctor__user", "doctor__department"):
        row = people[visit.doctor]
        if visit.status == AppointmentStatus.NO_SHOW:
            row["missed"] += 1
        elif visit.status == AppointmentStatus.COMPLETED:
            row["seen"] += 1
            row["again" if visit.visit_kind == VisitKind.FOLLOWUP else "new"] += 1
            if visit.called_at:
                row["waits"].append(visit.waited_minutes)
    rows = [
        {
            "doctor": doctor.display_name,
            "department": str(doctor.department or ""),
            **row,
            "wait": _average(row["waits"]),
        }
        for doctor, row in people.items()
    ]
    rows.sort(key=lambda row: (-row["seen"], row["doctor"]))
    return Sheet(
        [
            Column("doctor", _("Doctor")),
            Column("department", _("Department")),
            Column("seen", _("Seen"), NUMBER),
            Column("new", _("New"), NUMBER),
            Column("again", _("Follow-up"), NUMBER),
            Column("missed", _("Did not come"), NUMBER),
            Column("wait", _("Average wait (min)"), NUMBER),
        ],
        rows,
        {
            **add_up(rows, "seen", "new", "again", "missed"),
            "wait": _average([wait for row in rows for wait in row["waits"]]),
        },
        _bars(_("Patients seen"), rows, "doctor", "seen"),
        note=_("The wait is from arriving at the desk to being called in."),
    )


@report("patients", _("New patients"), ACTIVITY, ACTIVITY_PERM, about=_("By age and sex."))
def patients(f):
    bands = ((0, 4), (5, 17), (18, 39), (40, 59), (60, None))

    def band(label, low=None, high=None):
        return {"band": label, "low": low, "high": high, "male": 0, "female": 0, "other": 0}

    rows = [
        band(_("%(a)s and over") % {"a": low} if high is None else f"{low} - {high}", low, high)
        for low, high in bands
    ]
    unknown = band(_("Age not known"))
    new = Patient.objects.active().filter(registered_on__range=(f.period.start, f.period.end), **f.here())
    for person in new.only("gender", "date_of_birth", "died_on", "tenant"):
        age = person.age_years
        row = unknown
        if age is not None:
            row = next(r for r in rows if age >= r["low"] and (r["high"] is None or age <= r["high"]))
        row[person.gender if person.gender in ("male", "female") else "other"] += 1
    rows.append(unknown)
    for row in rows:
        row["all"] = row["male"] + row["female"] + row["other"]
    return Sheet(
        [
            Column("band", _("Age")),
            Column("male", _("Male"), NUMBER),
            Column("female", _("Female"), NUMBER),
            Column("other", _("Other"), NUMBER),
            Column("all", _("All"), NUMBER),
        ],
        rows,
        add_up(rows, "male", "female", "other", "all"),
        Chart(_("New patients"), [row["band"] for row in rows], [row["all"] for row in rows], "bar"),
    )


@report(
    "diagnoses",
    _("Diagnoses"),
    ACTIVITY,
    ACTIVITY_PERM,
    about=_("What patients came with, commonest first."),
    takes=("department", "doctor"),
)
def diagnoses(f):
    found = ConsultationDiagnosis.objects.filter(
        consultation__is_deleted=False,
        **f.within("consultation__seen_at"),
        **f.here("consultation__branch"),
    ).exclude(certainty="ruled_out")
    if f.department:
        found = found.filter(consultation__department=f.department)
    if f.doctor:
        found = found.filter(consultation__doctor=f.doctor)
    people = defaultdict(lambda: {"times": 0, "all": set(), "male": set(), "female": set()})
    for row in found.select_related("coded", "consultation__patient"):
        patient = row.consultation.patient
        key = (row.coded.code, row.coded.title) if row.coded else ("", row.text.strip().capitalize())
        entry = people[key]
        entry["times"] += 1
        entry["all"].add(patient.pk)
        if patient.gender in ("male", "female"):
            entry[patient.gender].add(patient.pk)
    rows = [
        {
            "code": code,
            "name": name,
            "patients": len(entry["all"]),
            "male": len(entry["male"]),
            "female": len(entry["female"]),
            "times": entry["times"],
        }
        for (code, name), entry in people.items()
    ]
    rows.sort(key=lambda row: (-row["patients"], row["name"]))
    return Sheet(
        [
            Column("code", _("ICD-10")),
            Column("name", _("Diagnosis")),
            Column("patients", _("Patients"), NUMBER),
            Column("male", _("Male"), NUMBER),
            Column("female", _("Female"), NUMBER),
            Column("times", _("Times written"), NUMBER),
        ],
        rows,
        {},
        _bars(_("Patients"), rows, "name", "patients"),
        note=_("Somebody with two diagnoses is on two lines, so the lines are not added up."),
    )


# --------------------------------------------------------------------- the wards


def beds_here(branch=None):
    rows = Bed.objects.filter(is_active=True)
    return rows.filter(room__ward__floor__block__branch=branch) if branch else rows


def census_by_day(period, branch=None):
    """Who was in a bed at the end of each day, and who came and went."""
    starts, ends = _midnight(period.start), _midnight(period.end + timedelta(days=1))
    now = timezone.now()
    stays = list(
        BedStay.objects.filter(
            Q(ended_at__isnull=True) | Q(ended_at__gt=starts),
            started_at__lt=ends,
            **({"admission__branch": branch} if branch else {}),
        ).values_list("started_at", "ended_at")
    )
    rows = Admission.objects.exclude(status=AdmissionStatus.CANCELLED)
    if branch:
        rows = rows.filter(branch=branch)
    came = _by_day(rows.filter(admitted_at__gte=starts, admitted_at__lt=ends), "admitted_at")
    gone = rows.filter(discharged_at__gte=starts, discharged_at__lt=ends)
    died = _by_day(gone.filter(outcome=Outcome.DIED), "discharged_at")
    went = _by_day(gone.exclude(outcome=Outcome.DIED), "discharged_at")
    beds = beds_here(branch).count()
    table = []
    for day in period.days:
        moment = min(_midnight(day + timedelta(days=1)), now)
        inside = None
        if _midnight(day) <= now:
            inside = sum(1 for start, end in stays if start < moment and (end is None or end >= moment))
        table.append(
            {
                "day": day,
                "came": came.get(day, 0),
                "went": went.get(day, 0),
                "died": died.get(day, 0),
                "inside": inside,
                "beds": beds,
                "full": percent(inside, beds) if inside is not None else None,
            }
        )
    return table


@report(
    "census",
    _("Beds and occupancy by day"),
    ACTIVITY,
    ACTIVITY_PERM,
    about=_("Admitted, gone home, died, and how full the hospital was."),
)
def census(f):
    rows = census_by_day(f.period, f.branch)
    known = [row for row in rows if row["inside"] is not None]
    nights = sum(row["inside"] for row in known)
    return Sheet(
        [
            Column("day", _("Day"), DAY),
            Column("came", _("Admitted"), NUMBER),
            Column("went", _("Discharged"), NUMBER),
            Column("died", _("Died"), NUMBER),
            Column("inside", _("In a bed at the end of the day"), NUMBER),
            Column("beds", _("Beds"), NUMBER),
            Column("full", _("Full"), PERCENT),
        ],
        rows,
        {
            **add_up(rows, "came", "went", "died"),
            "full": percent(nights, sum(row["beds"] for row in known)),
        },
        Chart(_("Beds in use (%)"), _days(f.period), [row["full"] for row in rows]),
        note=_(
            "Measured against the beds in use today. If beds were added or closed since, earlier days "
            "are out by that much."
        ),
    )


def nights_of(admission):
    """Midnights spent here. Somebody who came and went in one day counts as one."""
    came = timezone.localtime(admission.admitted_at).date()
    left = timezone.localtime(admission.discharged_at).date()
    return max((left - came).days, 1)


@report(
    "stays",
    _("Length of stay"),
    ACTIVITY,
    ACTIVITY_PERM,
    about=_("Of everybody who left in these days, by department."),
    takes=("department", "doctor"),
)
def stays(f):
    gone = Admission.objects.filter(
        status=AdmissionStatus.DISCHARGED, **f.within("discharged_at"), **f.here()
    ).select_related("department")
    if f.department:
        gone = gone.filter(department=f.department)
    if f.doctor:
        gone = gone.filter(consultant=f.doctor)
    groups = defaultdict(lambda: {"stays": [], "died": 0, "early": 0})
    for admission in gone:
        row = groups[str(admission.department or _("No department"))]
        row["stays"].append(nights_of(admission))
        row["died"] += admission.outcome == Outcome.DIED
        row["early"] += admission.outcome in (Outcome.LAMA, Outcome.ABSCONDED)
    rows = [
        {
            "department": name,
            "left": len(row["stays"]),
            "nights": sum(row["stays"]),
            "average": _average(row["stays"]),
            "longest": max(row["stays"]),
            "died": row["died"],
            "early": row["early"],
        }
        for name, row in sorted(groups.items())
    ]
    total = add_up(rows, "left", "nights", "died", "early")
    total["average"] = _average([n for row in groups.values() for n in row["stays"]])
    return Sheet(
        [
            Column("department", _("Department")),
            Column("left", _("Left"), NUMBER),
            Column("nights", _("Nights"), NUMBER),
            Column("average", _("Average nights"), NUMBER),
            Column("longest", _("Longest"), NUMBER),
            Column("died", _("Died"), NUMBER),
            Column("early", _("Against advice"), NUMBER),
        ],
        rows,
        total,
        _bars(_("Average nights"), rows, "department", "average"),
        note=_("Somebody who came and went on the same day counts as one night."),
    )


@report(
    "emergency",
    _("Emergency by triage level"),
    ACTIVITY,
    ACTIVITY_PERM,
    about=_("How many came, and how long until a doctor saw them."),
)
def emergency(f):
    labels = dict(EmergencyVisit._meta.get_field("level").choices)
    groups = defaultdict(lambda: {"came": 0, "waits": [], "admitted": 0, "unseen": 0, "died": 0})
    for visit in EmergencyVisit.objects.filter(**f.within("arrived_at"), **f.here()):
        row = groups[visit.level]
        row["came"] += 1
        if visit.seen_at:
            row["waits"].append(max(int((visit.seen_at - visit.arrived_at).total_seconds() // 60), 0))
        row["admitted"] += visit.disposition == Disposition.ADMITTED
        row["unseen"] += visit.disposition in (Disposition.UNSEEN, Disposition.AGAINST_ADVICE)
        row["died"] += visit.disposition in (Disposition.DIED, Disposition.BROUGHT_DEAD)
    rows = [
        {"level": str(labels.get(level, _("Not triaged"))), **row, "wait": _average(row["waits"])}
        for level, row in sorted(groups.items(), key=lambda pair: (pair[0] is None, pair[0] or 0))
    ]
    return Sheet(
        [
            Column("level", _("Level")),
            Column("came", _("Came"), NUMBER),
            Column("wait", _("Average wait for a doctor (min)"), NUMBER),
            Column("admitted", _("Admitted"), NUMBER),
            Column("unseen", _("Left unseen or against advice"), NUMBER),
            Column("died", _("Died"), NUMBER),
        ],
        rows,
        {
            **add_up(rows, "came", "admitted", "unseen", "died"),
            "wait": _average([wait for row in rows for wait in row["waits"]]),
        },
        Chart(_("Patients"), [row["level"] for row in rows], [row["came"] for row in rows], "bar"),
    )


# ---------------------------------------------------------------- tests and scans


def _times(name, found):
    """A turnaround table from [(group, hours, promised hours)]."""
    groups = defaultdict(list)
    for group, hours, promised in found:
        if hours is not None:
            groups[group].append((Decimal(str(hours)), promised))
    rows = [
        {
            "group": group,
            "reports": len(times),
            "average": _average([hours for hours, _p in times]),
            "slowest": max(hours for hours, _p in times),
            "on_time": percent(sum(1 for hours, promised in times if hours <= promised), len(times)),
        }
        for group, times in sorted(groups.items())
    ]
    return Sheet(
        [
            Column("group", name),
            Column("reports", _("Reports"), NUMBER),
            Column("average", _("Average hours"), NUMBER),
            Column("slowest", _("Slowest"), NUMBER),
            Column("on_time", _("Within the time promised"), PERCENT),
        ],
        rows,
        {},
        _bars(_("Average hours"), rows, "group", "average"),
    )


@report(
    "lab_times",
    _("Laboratory turnaround"),
    ACTIVITY,
    ACTIVITY_PERM,
    "lab.verify_laborder",
    about=_("From taking the sample to releasing the report."),
)
def lab_times(f):
    names = dict(LabSection.objects.values_list("pk", "name"))
    found = []
    orders = LabOrder.objects.released().filter(
        collected_at__isnull=False, **f.within("released_at"), **f.here()
    )
    for order in orders.prefetch_related("items__test"):
        tests = [item.test for item in order.items.all() if not item.is_cancelled]
        promised = max((test.turnaround_hours for test in tests), default=24)
        for section in {test.section_id for test in tests}:
            found.append((names.get(section, "--"), order.turnaround_hours, promised))
    sheet = _times(_("Section"), found)
    sheet.note = _(
        "An order with tests from two sections counts in both, and took as long as its slowest test. "
        "So the sections are not added up."
    )
    return sheet


@report(
    "imaging_times",
    _("Imaging turnaround"),
    ACTIVITY,
    ACTIVITY_PERM,
    "radiology.report_imagingstudy",
    about=_("From taking the pictures to signing the report."),
)
def imaging_times(f):
    studies = ImagingStudy.objects.filter(
        status=StudyStatus.REPORTED, performed_at__isnull=False, **f.within("reported_at"), **f.here()
    ).select_related("procedure__modality")
    return _times(
        _("Kind of scan"),
        [
            (
                study.procedure.modality.name,
                round((study.reported_at - study.performed_at).total_seconds() / 3600, 1),
                study.procedure.turnaround_hours,
            )
            for study in studies
        ],
    )


# ------------------------------------------------------------------------- money


@report(
    "revenue",
    _("Billed and collected by day"),
    MONEY_GROUP,
    MONEY_PERM,
    about=_("With discounts and credit notes."),
)
def revenue(f):
    bills = Bill.objects.issued().filter(**f.within("issued_at"), **f.here())
    count, billed = _by_day(bills, "issued_at"), _by_day(bills, "issued_at", Sum("total"))
    discount = _by_day(bills, "issued_at", Sum("discount"))
    notes = CreditNote.objects.filter(**f.within("written_at"), **f.here("bill__branch"))
    credit = _by_day(notes, "written_at", Sum("amount"))
    taken = billing.takings_by_day(f.period.start, f.period.end, f.branch)
    rows = [
        {
            "day": day,
            "bills": count.get(day, 0),
            "billed": money(billed.get(day)),
            "discount": money(discount.get(day)),
            "credited": money(credit.get(day)),
            "taken": money(taken.get(day)),
        }
        for day in f.period.days
    ]
    return Sheet(
        [
            Column("day", _("Day"), DAY),
            Column("bills", _("Bills"), NUMBER),
            Column("billed", _("Billed"), MONEY),
            Column("discount", _("Discount given"), MONEY),
            Column("credited", _("Credit notes"), MONEY),
            Column("taken", _("Collected"), MONEY),
        ],
        rows,
        add_up(rows, "bills", "billed", "discount", "credited", "taken"),
        Chart(_("Collected"), _days(f.period), [row["taken"] for row in rows]),
        note=_(
            "Collected is money in less refunds, with counter sales of medicines. It includes payments for "
            "older bills, so it does not match what was billed on the same day."
        ),
    )


def _lines(f):
    """What was charged for, on bills issued in these days."""
    return BillLine.objects.standing().filter(
        bill__status="issued", **f.within("bill__issued_at"), **f.here("bill__branch")
    )


def income_by_department(f):
    """{department: amount}. The service's own department first, then the doctor's."""
    found = defaultdict(Decimal)
    kinds = dict(LineKind.choices)
    names = dict(Department.objects.values_list("pk", "name"))
    rows = (
        _lines(f)
        .order_by()
        .values("kind", "service__department", "doctor__department")
        .annotate(n=Sum("amount"), back=Sum("credited"))
    )
    for row in rows:
        name = (
            names.get(row["service__department"])
            or names.get(row["doctor__department"])
            or str(kinds[row["kind"]])
        )
        found[name] += money(row["n"]) - money(row["back"])
    return found


def _shares(name, found, note=""):
    whole = sum(found.values(), Decimal(0))
    rows = [
        {"name": key, "amount": amount, "share": percent(amount, whole)}
        for key, amount in sorted(found.items(), key=lambda pair: -pair[1])
        if amount
    ]
    return Sheet(
        [
            Column("name", name),
            Column("amount", _("Income"), MONEY),
            Column("share", _("Share"), PERCENT),
        ],
        rows,
        {"amount": whole},
        _bars(_("Income"), rows, "name", "amount"),
        note=note,
    )


@report(
    "departments",
    _("Income by department"),
    MONEY_GROUP,
    MONEY_PERM,
    about=_("On bills issued in these days."),
)
def departments(f):
    return _shares(
        _("Department"),
        income_by_department(f),
        _(
            "After discount, tax and credit notes. Where neither the service nor the doctor has a "
            "department, the kind of charge is shown instead. Medicines sold at the counter are in the "
            "pharmacy reports."
        ),
    )


@report(
    "charges",
    _("Income by kind of charge"),
    MONEY_GROUP,
    MONEY_PERM,
    about=_("Beds, tests, operations, medicines."),
)
def charges(f):
    kinds, found = dict(LineKind.choices), {}
    for row in _lines(f).order_by().values("kind").annotate(n=Sum("amount"), back=Sum("credited")):
        found[str(kinds[row["kind"]])] = money(row["n"]) - money(row["back"])
    return _shares(_("Charge"), found, _("After discount, tax and credit notes."))


@report(
    "doctor_income",
    _("Income and commission by doctor"),
    MONEY_GROUP,
    MONEY_PERM,
    about=_("What their work was billed at, and what they earned."),
)
def doctor_income(f):
    found = defaultdict(lambda: {"bills": set(), "income": Decimal(0), "commission": Decimal(0)})
    names = {}
    for line in _lines(f).filter(doctor__isnull=False).select_related("doctor__user"):
        names[line.doctor_id] = line.doctor.display_name
        row = found[line.doctor_id]
        row["bills"].add(line.bill_id)
        row["income"] += money(line.amount) - money(line.credited)
    earned = CommissionEntry.objects.filter(
        earned_on__range=(f.period.start, f.period.end), **f.here("bill__branch")
    )
    for entry in earned.select_related("doctor__user"):
        names[entry.doctor_id] = entry.doctor.display_name
        found[entry.doctor_id]["commission"] += entry.amount
    rows = [
        {
            "doctor": names[key],
            "bills": len(row["bills"]),
            "income": row["income"],
            "commission": money(row["commission"]),
        }
        for key, row in found.items()
    ]
    rows.sort(key=lambda row: (-row["income"], row["doctor"]))
    return Sheet(
        [
            Column("doctor", _("Doctor")),
            Column("bills", _("Bills"), NUMBER),
            Column("income", _("Income"), MONEY),
            Column("commission", _("Commission"), MONEY),
        ],
        rows,
        add_up(rows, "income", "commission"),
        _bars(_("Income"), rows, "doctor", "income"),
        note=_("Income is for what they did themselves. Commission also counts patients they sent."),
    )


@report("discounts", _("Discounts"), MONEY_GROUP, MONEY_PERM, about=_("By reason."))
def discounts(f):
    found = (
        Bill.objects.issued()
        .filter(discount__gt=0, **f.within("issued_at"), **f.here())
        .order_by()
        .values("discount_reason__name")
        .annotate(n=Sum("discount"), bills=Count("pk"))
        .order_by("-n")
    )
    rows = [
        {
            "reason": row["discount_reason__name"] or _("No reason given"),
            "bills": row["bills"],
            "discount": money(row["n"]),
        }
        for row in found
    ]
    return Sheet(
        [
            Column("reason", _("Reason")),
            Column("bills", _("Bills"), NUMBER),
            Column("discount", _("Discount"), MONEY),
        ],
        rows,
        add_up(rows, "bills", "discount"),
        _bars(_("Discount"), rows, "reason", "discount"),
    )


@report(
    "dues",
    _("What patients owe"),
    MONEY_GROUP,
    MONEY_PERM,
    about=_("By how long it has been owed."),
    has_period=False,
)
def dues(f):
    bills, ages = billing.dues(f.branch)
    rows = [
        {
            "bill": bill.number,
            "patient": bill.patient.full_name,
            "phone": bill.patient.phone,
            "issued": timezone.localtime(bill.issued_at).date(),
            "days": bill.days,
            "due": bill.due,
            "note": bill.last_note.note if bill.last_note else "",
        }
        for bill in bills
    ]
    chart = Chart(_("Owed"), [age["label"] for age in ages], [age["amount"] for age in ages], "bar")
    return Sheet(
        [
            Column("bill", _("Bill")),
            Column("patient", _("Patient")),
            Column("phone", _("Phone")),
            Column("issued", _("Issued"), DAY),
            Column("days", _("Days"), NUMBER),
            Column("due", _("Owed"), MONEY),
            Column("note", _("Last said")),
        ],
        rows,
        add_up(rows, "due"),
        chart if rows else None,
        headlines=[(age["label"], age["amount"]) for age in ages] if rows else [],
    )


@report(
    "claims",
    _("Insurance claims"),
    MONEY_GROUP,
    MONEY_PERM,
    about=_("Where each claim has got to, and what is still to come."),
    has_period=False,
)
def claims(f):
    figures = ("claims", "claimed", "settled", "left")
    found = defaultdict(lambda: dict.fromkeys(figures, Decimal(0)))
    for claim in Claim.objects.filter(**f.here("bill__branch")):
        row = found[claim.status]
        row["claims"] += 1
        row["claimed"] += claim.claimed
        row["settled"] += claim.settled
        row["left"] += claim.balance
    rows = [{"status": str(label), **found[key]} for key, label in ClaimStatus.choices if key in found]
    chart = Chart(_("Claims"), [row["status"] for row in rows], [row["claims"] for row in rows], "bar")
    return Sheet(
        [
            Column("status", _("State")),
            Column("claims", _("Claims"), NUMBER),
            Column("claimed", _("Claimed"), MONEY),
            Column("settled", _("Paid"), MONEY),
            Column("left", _("Still to come"), MONEY),
        ],
        rows,
        add_up(rows, *figures),
        chart if rows else None,
        note=_("A claim that has no bill yet belongs to no branch, so it shows only for all branches."),
    )


# ---------------------------------------------------------------------- pharmacy


def stores_here(branch=None):
    return Store.objects.filter(**({"branch": branch} if branch else {}))


@report(
    "medicine_sales",
    _("Medicine sales by day"),
    PHARMACY,
    PHARMACY_PERM,
    about=_("At the counter and to the wards."),
)
def medicine_sales(f):
    sales = Sale.objects.filter(**f.within("sold_at"), **f.here("store__branch"))
    counter = _by_day(sales.filter(admission__isnull=True), "sold_at", Sum("total"))
    ward = _by_day(sales.filter(admission__isnull=False), "sold_at", Sum("total"))
    count = _by_day(sales, "sold_at")
    returns = SaleReturn.objects.filter(**f.within("returned_at"), **f.here("sale__store__branch"))
    back = _by_day(returns, "returned_at", Sum("refund"))
    rows = [
        {
            "day": day,
            "sales": count.get(day, 0),
            "counter": money(counter.get(day)),
            "ward": money(ward.get(day)),
            "back": money(back.get(day)),
        }
        for day in f.period.days
    ]
    for row in rows:
        row["net"] = row["counter"] + row["ward"] - row["back"]
    return Sheet(
        [
            Column("day", _("Day"), DAY),
            Column("sales", _("Sales"), NUMBER),
            Column("counter", _("At the counter"), MONEY),
            Column("ward", _("To the wards"), MONEY),
            Column("back", _("Brought back"), MONEY),
            Column("net", _("Sales less returns"), MONEY),
        ],
        rows,
        add_up(rows, "sales", "counter", "ward", "back", "net"),
        Chart(_("Sales less returns"), _days(f.period), [row["net"] for row in rows]),
    )


@report(
    "medicines",
    _("Medicines sold, and the margin"),
    PHARMACY,
    PHARMACY_PERM,
    about=_("At what each batch cost."),
)
def medicines(f):
    found = {}
    for store in stores_here(f.branch):
        table, _totals = pharmacy.margins(store, f.period.start, f.period.end)
        for line in table:
            row = found.setdefault(
                line["medicine"].pk,
                {"medicine": str(line["medicine"]), "units": 0, "income": Decimal(0), "cost": Decimal(0)},
            )
            for key in ("units", "income", "cost"):
                row[key] += line[key]
    rows = sorted(found.values(), key=lambda row: -row["income"])
    for row in rows:
        row["margin"] = row["income"] - row["cost"]
        row["percent"] = percent(row["margin"], row["income"])
    total = add_up(rows, "units", "income", "cost", "margin")
    total["percent"] = percent(total["margin"], total["income"])
    return Sheet(
        [
            Column("medicine", _("Medicine")),
            Column("units", _("Units"), NUMBER),
            Column("income", _("Income"), MONEY),
            Column("cost", _("Cost"), MONEY),
            Column("margin", _("Margin"), MONEY),
            Column("percent", _("Margin (%)"), PERCENT),
        ],
        rows,
        total,
        _bars(_("Income"), rows, "medicine", "income"),
    )


@report(
    "stock_value",
    _("Medicine stock and what it is worth"),
    PHARMACY,
    PHARMACY_PERM,
    about=_("And how much of it is about to expire."),
    has_period=False,
)
def stock_value(f):
    today = timezone.localdate()
    soon = today + timedelta(days=90)
    sums = ("cost", "price", "soon", "expired")
    rows = []
    for store in stores_here(f.branch):
        row = {"store": store.name, "units": 0, **dict.fromkeys(sums, Decimal(0))}
        for level in StockLevel.objects.in_stock().filter(store=store).select_related("batch"):
            batch, cost = level.batch, level.quantity * level.batch.unit_cost
            row["units"] += level.quantity
            row["cost"] += cost
            row["price"] += level.quantity * batch.sale_price
            if batch.expires_on < today:
                row["expired"] += cost
            elif batch.expires_on <= soon:
                row["soon"] += cost
        rows.append({**row, **{key: money(row[key]) for key in sums}})
    return Sheet(
        [
            Column("store", _("Store")),
            Column("units", _("Units"), NUMBER),
            Column("cost", _("What it cost"), MONEY),
            Column("price", _("What it sells for"), MONEY),
            Column("soon", _("Expires within 90 days"), MONEY),
            Column("expired", _("Already expired"), MONEY),
        ],
        rows,
        add_up(rows, "units", *sums),
        _bars(_("What it cost"), rows, "store", "cost"),
    )


@report(
    "expiry",
    _("Medicines about to expire"),
    PHARMACY,
    PHARMACY_PERM,
    about=_("Within 90 days, and what already has."),
    has_period=False,
)
def expiry(f):
    today = timezone.localdate()
    levels = (
        StockLevel.objects.in_stock()
        .filter(store__in=stores_here(f.branch), batch__expires_on__lte=today + timedelta(days=90))
        .select_related("batch__medicine", "store")
        .first_to_expire()
    )
    rows = [
        {
            "medicine": str(level.batch.medicine),
            "batch": level.batch.batch_no,
            "store": level.store.name,
            "expires": level.batch.expires_on,
            "days": (level.batch.expires_on - today).days,
            "units": level.quantity,
            "cost": money(level.quantity * level.batch.unit_cost),
        }
        for level in levels
    ]
    bands = [
        (_("Already expired"), [row for row in rows if row["days"] < 0]),
        (_("Within 30 days"), [row for row in rows if 0 <= row["days"] <= 30]),
        (_("31 to 60"), [row for row in rows if 30 < row["days"] <= 60]),
        (_("61 to 90"), [row for row in rows if row["days"] > 60]),
    ]
    worth = [(label, sum((row["cost"] for row in group), Decimal(0))) for label, group in bands]
    chart = Chart(_("What it cost"), [label for label, _n in worth], [n for _label, n in worth], "bar")
    return Sheet(
        [
            Column("medicine", _("Medicine")),
            Column("batch", _("Batch")),
            Column("store", _("Store")),
            Column("expires", _("Expires"), DAY),
            Column("days", _("Days left"), NUMBER),
            Column("units", _("Units"), NUMBER),
            Column("cost", _("What it cost"), MONEY),
        ],
        rows,
        add_up(rows, "units", "cost"),
        chart if rows else None,
        headlines=worth if rows else [],
    )


# ------------------------------------------------------------------------- staff

#: The register is worked out day by day for each person, so a year of it for everybody is
#: more than a page should be asked for.
LONGEST_REGISTER = 92


@report(
    "attendance",
    _("Attendance"),
    STAFF,
    STAFF_PERM,
    about=_("Present, late, absent, leave and overtime."),
    takes=("department",),
)
def attendance(f):
    start = max(f.period.start, f.period.end - timedelta(days=LONGEST_REGISTER - 1))
    people = (
        Employee.objects.filter(
            Q(left_on__isnull=True) | Q(left_on__gte=start), joined_on__lte=f.period.end, **f.here()
        )
        .select_related("department", "shift")
        .order_by("full_name")
    )
    if f.department:
        people = people.filter(department=f.department)
    sheet = MonthSheet(people, start, f.period.end)
    rows = []
    for person in sheet.employees:
        row = sheet.person(person)
        rows.append(
            {
                "name": person.full_name,
                "department": str(person.department or ""),
                "worked": row["worked"],
                "late": row["late"],
                "absent": row["absent"],
                "leave": row["leave"],
                "overtime": round(Decimal(row["overtime"]) / 60, 1),
            }
        )
    note = ""
    if start > f.period.start:
        note = _("Only the last %(n)s days of what you asked for are shown.") % {"n": LONGEST_REGISTER}
    return Sheet(
        [
            Column("name", _("Name")),
            Column("department", _("Department")),
            Column("worked", _("Days worked"), NUMBER),
            Column("late", _("Late"), NUMBER),
            Column("absent", _("Absent"), NUMBER),
            Column("leave", _("Leave"), NUMBER),
            Column("overtime", _("Overtime (hours)"), NUMBER),
        ],
        rows,
        add_up(rows, "worked", "late", "absent", "leave", "overtime"),
        _bars(_("Days absent"), rows, "name", "absent"),
        note=note,
    )


#: The clinic each of the activity reports is about, narrower than "any clinic".
for _key, _modules in {
    "visits": ("opd",),
    "doctors": ("opd",),
    "diagnoses": ("opd", "ipd", "emergency"),
    "census": ("ipd",),
    "stays": ("ipd",),
    "emergency": ("emergency",),
    "lab_times": ("lab",),
    "imaging_times": ("radiology",),
}.items():
    REPORTS[_key] = replace(REPORTS[_key], modules=_modules)
