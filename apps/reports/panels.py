"""What each person sees when they sign in: only figures they could open the page for."""

from dataclasses import dataclass

from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from apps.appointments.models import WAITING_STATUSES, Appointment, AppointmentStatus
from apps.billing import reports as billing
from apps.core.numbered import money
from apps.emergency.models import EmergencyVisit
from apps.hrm.models import Attendance
from apps.ipd.models import BedStay
from apps.lab.models import LabOrder
from apps.pharmacy.models import Sale, SaleReturn
from apps.radiology.models import ImagingStudy

from . import library
from .kit import REPORTS, Chart, Filters, percent
from .periods import Period, resolve

MOST_CHARTS = 4


@dataclass
class Tile:
    label: str
    value: object
    hint: str = ""
    url: str = ""
    tone: str = "primary"
    is_money: bool = False


def _here(branch, path="branch"):
    return {path: branch} if branch else {}


def tiles(user, branch=None):
    today, found, can = timezone.localdate(), [], user.has_perm
    visits = Appointment.objects.on(today).exclude(status=AppointmentStatus.CANCELLED)
    doctor = getattr(user, "doctor", None)
    if doctor is not None and can("appointments.view_appointment"):
        own = list(visits.filter(doctor=doctor).values_list("status", flat=True))
        found.append(
            Tile(
                _("My patients today"),
                len(own),
                _("%(seen)s seen, %(waiting)s waiting")
                % {
                    "seen": own.count(AppointmentStatus.COMPLETED),
                    "waiting": sum(status in WAITING_STATUSES for status in own),
                },
                reverse("appointments:queue"),
            )
        )
    elif can("appointments.view_appointment"):
        states = list(visits.filter(**_here(branch)).values_list("status", flat=True))
        found.append(
            Tile(
                _("Clinic patients today"),
                len(states),
                _("%(seen)s seen, %(waiting)s waiting")
                % {
                    "seen": states.count(AppointmentStatus.COMPLETED),
                    "waiting": sum(status in WAITING_STATUSES for status in states),
                },
                reverse("appointments:list"),
            )
        )
    if can("ipd.view_admission"):
        inside = BedStay.objects.filter(ended_at__isnull=True, **_here(branch, "admission__branch")).count()
        beds = library.beds_here(branch).count()
        found.append(
            Tile(
                _("In a bed now"),
                inside,
                _("%(full)s%% of %(beds)s beds") % {"full": percent(inside, beds) or 0, "beds": beds},
                reverse("ipd:board"),
                "info",
            )
        )
    if can("emergency.view_emergencyvisit"):
        here = EmergencyVisit.objects.here().filter(**_here(branch))
        found.append(
            Tile(
                _("In emergency now"),
                here.count(),
                _("%(n)s waiting for a doctor") % {"n": here.filter(seen_at__isnull=True).count()},
                reverse("emergency:board"),
                "danger",
            )
        )
    found += _waiting_tests(can, branch)
    if can("billing.report_bill"):
        taken = billing.takings_by_day(today, today, branch).get(today, 0)
        bills, _ages = billing.dues(branch)
        found += [
            Tile(
                _("Collected today"),
                money(taken),
                _("Less refunds"),
                reverse("billing:home"),
                "success",
                True,
            ),
            Tile(
                _("Patients owe"),
                money(sum(bill.due for bill in bills)),
                _("On %(n)s bills") % {"n": len(bills)},
                reverse("billing:dues"),
                "warning",
                True,
            ),
        ]
    if can("pharmacy.report_sale"):
        sales = Sale.objects.filter(sold_at__date=today, **_here(branch, "store__branch"))
        back = SaleReturn.objects.filter(returned_at__date=today, **_here(branch, "sale__store__branch"))
        net = money(sales.aggregate(n=Sum("total"))["n"]) - money(back.aggregate(n=Sum("refund"))["n"])
        found.append(
            Tile(
                _("Medicine sales today"),
                net,
                _("Sales made: %(n)s") % {"n": sales.count()},
                reverse("reports:report", args=["medicine_sales"]),
                "accent",
                True,
            )
        )
    if can("hrm.report_employee"):
        found.append(
            Tile(
                _("Staff in today"),
                Attendance.objects.filter(
                    on_date=today, came_at__isnull=False, **_here(branch, "employee__branch")
                ).count(),
                _("Signed in so far"),
                reverse("hrm:attendance"),
                "info",
            )
        )
    return found


def _waiting_tests(can, branch):
    if can("lab.view_laborder") and (can("lab.collect_laborder") or can("lab.verify_laborder")):
        rows = LabOrder.objects.filter(**_here(branch))
        late = rows.overdue().count()
        yield Tile(
            _("Laboratory orders open"),
            rows.open().count(),
            _("%(n)s late") % {"n": late},
            reverse("lab:worklist"),
            "warning" if late else "info",
        )
    if can("radiology.report_imagingstudy"):
        rows = ImagingStudy.objects.filter(**_here(branch))
        late = rows.overdue().count()
        yield Tile(
            _("Scans to report"),
            rows.to_report().count(),
            _("%(n)s late") % {"n": late},
            reverse("radiology:list"),
            "warning" if late else "info",
        )


def charts(user, branch=None):
    """[{title, note, url, chart}], each one measure over one axis."""
    can, found, today = user.has_perm, [], timezone.localdate()
    month = Filters(resolve("30_days"), branch)
    days = [date_format(day, "j M") for day in month.period.days]

    def add(title, note, chart, key=""):
        # A row of flat zeroes is not worth a quarter of somebody's screen.
        if chart is not None and any(chart.values):
            report = REPORTS.get(key)
            url = reverse("reports:report", args=[key]) if report and report.allows(user) else ""
            found.append(
                {
                    "id": f"chart-{len(found) + 1}",
                    "title": title,
                    "note": note,
                    "url": url,
                    "chart": chart.as_json(),
                    "rows": list(zip(chart.labels, chart.values, strict=True)),
                }
            )

    last = _("Last 30 days")
    if can("billing.report_bill"):
        taken = billing.takings_by_day(month.period.start, month.period.end, branch)
        values = [taken.get(day, 0) for day in month.period.days]
        add(_("Collected each day"), last, Chart(_("Collected"), days, values), "revenue")
        so_far = Filters(Period(today.replace(day=1), today, "month"), branch)
        sheet = library.departments(so_far)
        add(_("Income by department"), _("This month"), sheet.chart, "departments")
    doctor = getattr(user, "doctor", None)
    if doctor is not None or can(library.ACTIVITY_PERM):
        who = Filters(month.period, None if doctor else branch, None, doctor)
        sheet = library.visits(who)
        title = _("Patients I saw each day") if doctor else _("Clinic patients seen each day")
        add(title, last, sheet.chart, "" if doctor else "visits")
    if can(library.ACTIVITY_PERM):
        rows = library.census_by_day(month.period, branch)
        chart = Chart(_("Beds in use (%)"), days, [row["full"] for row in rows])
        add(_("How full the beds were"), last, chart, "census")
    if can("pharmacy.report_sale"):
        add(_("Medicine sales each day"), last, library.medicine_sales(month).chart, "medicine_sales")
    return found[:MOST_CHARTS]
