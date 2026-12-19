"""Staff records, attendance and leave, and what everybody can see about themselves."""

import csv
from datetime import datetime

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardMixin
from apps.core.pages import (
    ActionsView,
    EditPage,
    FormPage,
    ListPage,
    SectionMixin,
    badge_column,
    open_column,
    say,
)
from apps.masters.models import Department
from apps.staff.views import parse_day

from . import payroll, people, timekeeping
from .forms import (
    AdjustForm,
    ContractForm,
    DocumentForm,
    EmployeeForm,
    ExitForm,
    ImportForm,
    LeaveForForm,
    LeaveForm,
    ReasonForm,
    SalaryForm,
)
from .models import (
    Contract,
    DayState,
    Employee,
    EmploymentKind,
    LeaveApplication,
    LeaveStatus,
    Loan,
    Payslip,
    RunStatus,
    SalaryStructure,
    StaffDocument,
)
from .people import HrError


class HrMixin(SectionMixin):
    section = (_("HR"), "hrm:home")
    section_permission = "hrm.view_employee"
    active_menu = "hr"

    def department(self):
        pk = self.request.GET.get("department", "")
        return Department.objects.filter(pk=pk).first() if pk.isdigit() else None

    def staff(self, start, end):
        """Who the attendance pages are about: one branch, perhaps one department."""
        rows = Employee.objects.between(start, end).filter(**self.here())
        department = self.department()
        return (rows.filter(department=department) if department else rows).select_related(
            "designation", "department", "shift"
        )


def month_from(request, name="month"):
    """`2026-03` from the address, or this month."""
    try:
        return datetime.strptime(request.GET.get(name, ""), "%Y-%m").date()
    except ValueError:
        return timezone.localdate().replace(day=1)


# ------------------------------------------------------------------------ home


class HomeView(HrMixin, View):
    permission_required = "hrm.view_employee"
    page_title = _("HR")

    def get(self, request):
        today = timezone.localdate()
        staff = list(self.staff(today, today))
        sheet = timekeeping.MonthSheet(staff, today, today)
        days = [(person, sheet.day(person, today)) for person in staff]
        waiting = LeaveApplication.objects.waiting().filter(employee__in=staff)
        return self.page(
            "hrm/home.html",
            {
                "breadcrumbs": [],
                "head_count": len(staff),
                "present_count": sum(1 for _person, day in days if day.worked),
                "due_count": sum(1 for person, _day in days if sheet.is_working_day(person, today)),
                "away": [(person, day) for person, day in days if day.css == "day-leave"],
                "waiting": waiting.select_related("employee", "leave_type").order_by("from_date")[:10],
                "waiting_count": waiting.count(),
                "overtime_count": timekeeping.overtime_waiting().filter(employee__in=staff).count(),
                "contracts": Contract.objects.ending().filter(employee__in=staff)[:10],
                "documents": StaffDocument.objects.ending().filter(employee__in=staff)[:10],
                "leaving": Employee.objects.filter(left_on__gte=today, **self.here())[:10],
                "in_now": timekeeping.in_now(staff),
            },
        )


# ------------------------------------------------------------------- employees


class EmployeeTable(ServerSideDataTableView):
    model = Employee
    permission_required = "hrm.view_employee"
    export_filename = "staff"
    default_order = ("full_name",)
    columns = [
        DataTableColumn("number", title=_("No.")),
        DataTableColumn("full_name", title=_("Name")),
        DataTableColumn("designation", field="designation__name", title=_("Designation")),
        DataTableColumn("department", field="department__name", title=_("Department")),
        DataTableColumn("phone", title=_("Phone")),
        DataTableColumn("joined_on", title=_("Joined"), searchable=False),
        badge_column(orderable=False),
        open_column("hrm:employee"),
    ]

    def get_base_queryset(self):
        rows = Employee.objects.select_related("designation", "department")
        return rows.filter(branch=self.request.branch) if self.request.branch else rows

    def filter_queryset(self, queryset):
        show, today = self.request.GET.get("show") or "", timezone.localdate()
        if show == "left":
            return queryset.filter(left_on__lt=today)
        if show in EmploymentKind.values:
            queryset = queryset.filter(kind=show)
        return queryset.filter(Q(left_on__isnull=True) | Q(left_on__gte=today))


class EmployeeListView(HrMixin, ListPage):
    permission_required = "hrm.view_employee"
    page_title = _("Staff")
    active_menu = "hr_staff"
    table, data_url = EmployeeTable, "hrm:employees_data"
    filters = [
        ("", _("Working here")),
        ("probation", _("On probation")),
        ("contract", _("On contract")),
        ("left", _("Left")),
    ]
    add = (_("Add somebody"), "hrm:employee_add", "hrm.add_employee")


class EmployeeFormMixin(HrMixin):
    active_menu, crumb = "hr_staff", (_("Staff"), "hrm:employees")
    form_class, template = EmployeeForm, "hrm/employee_form.html"


class EmployeeAddView(EmployeeFormMixin, FormPage):
    permission_required = "hrm.add_employee"
    page_title = _("Add somebody")
    done = _("Added. Next: their contract and their salary.")

    def initial(self):
        return {"branch": self.likely_branch()}

    def save(self, form):
        return people.hire(form.save(commit=False), actor=self.request.user)


class EmployeeEditView(EmployeeFormMixin, EditPage):
    permission_required = "hrm.change_employee"
    page_title = _("Change their record")

    def row(self):
        return get_object_or_404(Employee.objects.all(), pk=self.kwargs["pk"])

    def save(self, form):
        return people.change(form.save(commit=False))


class EmployeeView(HrMixin, ActionsView):
    permission_required = "hrm.view_employee"
    active_menu, crumb = "hr_staff", (_("Staff"), "hrm:employees")
    template = "hrm/employee.html"
    ACTIONS = {
        "contract": ("hrm.add_contract", ContractForm, _("Contract saved.")),
        "document": ("hrm.add_staffdocument", DocumentForm, _("Document saved.")),
        "salary": ("hrm.add_salary", SalaryForm, _("Salary saved.")),
        "adjust": ("hrm.add_leaveadjustment", AdjustForm, _("Saved.")),
        "exit": ("hrm.exit_employee", ExitForm, _("Recorded.")),
        "return": ("hrm.exit_employee", ReasonForm, _("They are back.")),
    }

    def find(self, pk):
        rows = Employee.objects.select_related(
            "branch", "department", "designation", "manager", "shift", "user", "mode", "exited_by"
        )
        return get_object_or_404(rows, pk=pk)

    def context(self, person):
        args, today, user = self.form_args(), timezone.localdate(), self.request.user
        start, end = people.month_bounds(today)
        sees_pay = user.has_perm("hrm.view_salary")
        salary = person.salary_on(today)
        loans = person.loans.owing()
        return {
            "person": person,
            "page_title": person.full_name,
            "month": timekeeping.MonthSheet([person], start, end).person(person),
            "sees_pay": sees_pay,
            "salary": salary if sees_pay else None,
            "salaries": person.salaries.select_related("structure", "set_by") if sees_pay else [],
            "slips": (
                person.payslips.exclude(run__status=RunStatus.DRAFT)
                .select_related("run")
                .order_by("-run__month")[:6]
                if user.has_perm("hrm.view_payslip")
                else []
            ),
            "loans": loans if user.has_perm("hrm.view_loan") else [],
            "owes": sum(loan.left for loan in loans),
            "contracts": person.contracts.all(),
            "documents": person.documents.all(),
            "balances": people.balances(person),
            "leave": person.leave.select_related("leave_type")[:6],
            "team": person.team.filter(left_on__isnull=True),
            "contract_form": ContractForm(initial={"starts_on": today, "kind": person.kind}, **args),
            "document_form": DocumentForm(**args),
            "salary_form": SalaryForm(
                initial={
                    "structure": salary.structure_id if salary else self.only_structure(),
                    "starts_on": today.replace(day=1) if salary else person.joined_on,
                    "reason": "increment" if salary else "start",
                },
                **args,
            ),
            "adjust_form": AdjustForm(initial={"year": today.year}, **args),
            "exit_form": ExitForm(**args),
            "return_form": ReasonForm(**args),
        }

    def only_structure(self):
        rows = list(SalaryStructure.objects.active()[:2])
        return rows[0].pk if len(rows) == 1 else None

    def do_contract(self, person, data):
        people.add_contract(person, actor=self.request.user, **data)

    def do_document(self, person, data):
        people.add_document(person, actor=self.request.user, **data)

    def do_salary(self, person, data):
        payroll.set_salary(person, actor=self.request.user, **data)

    def do_adjust(self, person, data):
        people.adjust(person, actor=self.request.user, **data)

    def do_exit(self, person, data):
        people.let_go(person, actor=self.request.user, **data)

    def do_return(self, person, data):
        people.take_back(person, actor=self.request.user, **data)


class _FileView(HrMixin, View):
    """Papers about somebody never have an address a stranger could guess."""

    model = None

    def get(self, request, pk):
        row = get_object_or_404(self.model.objects.all(), pk=pk)
        if not row.file:
            raise Http404
        response = FileResponse(row.file.open("rb"))
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "private, no-store"
        return response


class ContractFileView(_FileView):
    model, permission_required = Contract, "hrm.view_contract"


class DocumentFileView(_FileView):
    model, permission_required = StaffDocument, "hrm.view_staffdocument"


# ------------------------------------------------------------------ attendance


class DayView(HrMixin, View):
    """Everybody on one day, as a sheet to fill in or put right."""

    permission_required = "hrm.view_attendance"
    page_title = _("Attendance")
    active_menu = "hr_attendance"

    def day(self):
        day = parse_day(self.request.GET.get("day")) or timezone.localdate()
        return min(day, timezone.localdate())

    def respond(self, typed=None, status=200):
        day = self.day()
        staff = list(self.staff(day, day))
        sheet = timekeeping.MonthSheet(staff, day, day)
        rows = []
        for person in staff:
            row = sheet.rows.get((person.pk, day))
            shown = {
                "state": row.state if row else "",
                "came": self.clock(row.came_at) if row else "",
                "left": self.clock(row.left_at) if row else "",
                "note": row.note if row else "",
            }
            if typed:
                shown = {name: typed.get(f"{name}_{person.pk}", "") for name in shown}
            rows.append(
                {
                    "person": person,
                    "day": sheet.day(person, day),
                    "row": row,
                    "shift": sheet.shift(person, day),
                    **shown,
                }
            )
        context = {
            "rows": rows,
            "day": day,
            "today": timezone.localdate(),
            "states": DayState.choices,
            "departments": Department.objects.active().filter(**self.here()),
            "department": self.department(),
            "can_mark": self.request.user.has_perm("hrm.add_attendance"),
        }
        return self.page("hrm/day.html", context, status=status)

    def clock(self, moment):
        return timezone.localtime(moment).strftime("%H:%M") if moment else ""

    def get(self, request):
        return self.respond()

    def post(self, request):
        if not request.user.has_perm("hrm.add_attendance"):
            raise PermissionDenied
        day, count, errors = self.day(), 0, []
        sheet = timekeeping.MonthSheet(self.staff(day, day), day, day)
        for person in sheet.employees:
            typed = {
                name: request.POST.get(f"{name}_{person.pk}", "").strip()
                for name in ("state", "came", "left", "note")
            }
            if f"state_{person.pk}" not in request.POST:
                continue
            row = sheet.rows.get((person.pk, day))
            before = {
                "state": row.state if row else "",
                "came": self.clock(row.came_at) if row else "",
                "left": self.clock(row.left_at) if row else "",
                "note": row.note if row else "",
            }
            if typed == before:
                continue
            try:
                if typed["state"]:
                    timekeeping.mark(
                        person,
                        day,
                        state=self.state(typed["state"]),
                        came=self.time(typed["came"]),
                        left=self.time(typed["left"]),
                        note=typed["note"],
                        actor=request.user,
                    )
                elif typed["came"]:
                    raise ValidationError(
                        _("%(name)s: choose what the day was.") % {"name": person.full_name}
                    )
                else:
                    timekeeping.unmark(person, day)
                count += 1
            except ValidationError as exc:
                errors += exc.messages
        if count:
            messages.success(request, _("%(n)s saved.") % {"n": count})
        for error in errors:
            messages.error(request, error)
        if errors:
            return self.respond(request.POST, status=400)
        return redirect(request.get_full_path())

    def state(self, value):
        if value not in DayState.values:
            raise ValidationError(_("Choose present, half day or absent."))
        return value

    def time(self, value):
        if not value:
            return None
        try:
            return datetime.strptime(value[:5], "%H:%M").time()
        except ValueError:
            raise ValidationError(_("'%(what)s' is not a time.") % {"what": value}) from None


class RegisterView(HrMixin, View):
    """A month on one page, the way the paper register was ruled."""

    permission_required = "hrm.view_attendance"
    page_title = _("Attendance register")
    active_menu = "hr_register"

    def get(self, request):
        start, end = people.month_bounds(month_from(request))
        sheet = timekeeping.MonthSheet(self.staff(start, end), start, end)
        rows = [sheet.person(person) for person in sheet.employees]
        if request.GET.get("export") == "csv":
            return self.csv(sheet, rows, start)
        return self.page(
            "hrm/register.html",
            {
                "month": start,
                "days": sheet.days,
                "rows": rows,
                "departments": Department.objects.active().filter(**self.here()),
                "department": self.department(),
            },
        )

    def csv(self, sheet, rows, start):
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="attendance-{start:%Y-%m}.csv"'
        response.write("﻿")
        writer = csv.writer(response)
        totals = [_("Worked"), _("Late"), _("Absent"), _("Leave"), _("Without pay"), _("Overtime (minutes)")]
        writer.writerow([_("No."), _("Name"), *(day.isoformat() for day in sheet.days), *totals])
        for row in rows:
            figures = [row[name] for name in ("worked", "late", "absent", "leave", "unpaid", "overtime")]
            writer.writerow(
                [row["person"].number, row["person"].full_name, *(day.code for day in row["days"]), *figures]
            )
        return response


class ImportView(HrMixin, FormPage):
    permission_required = "hrm.add_attendance"
    page_title = _("Read the attendance machine")
    active_menu, crumb = "hr_attendance", (_("Attendance"), "hrm:attendance")
    form_class, template, save_label, done = ImportForm, "hrm/import.html", _("Read it"), None

    def save(self, form):
        rows = timekeeping.read_punches(form.cleaned_data["file"])
        return timekeeping.import_punches(self.request.tenant, rows)

    def after(self, made):
        messages.success(
            self.request,
            _("%(added)s new clock times for %(people)s people. %(days)s days worked out.") % made,
        )
        if made["unknown"]:
            who = ", ".join(f"{number} ({count})" for number, count in made["unknown"][:20])
            messages.warning(
                self.request,
                _("Nobody here has these numbers, so their times were left out: %(who)s") % {"who": who},
            )
        return redirect("hrm:register")


class OvertimeView(HrMixin, View):
    """Time after hours that nobody has agreed to pay for yet."""

    permission_required = "hrm.approve_attendance"
    page_title = _("Overtime to approve")
    active_menu = "hr_overtime"

    def rows(self):
        rows = timekeeping.overtime_waiting().select_related("employee__department", "shift")
        if self.request.branch:
            rows = rows.filter(employee__branch=self.request.branch)
        return rows.order_by("on_date", "employee__full_name")

    def get(self, request):
        return self.page("hrm/overtime.html", {"rows": self.rows()[:200], "count": self.rows().count()})

    def post(self, request):
        count, failed = 0, False
        wanted = {key[4:]: value for key, value in request.POST.items() if key.startswith("pay_")}
        rows = {str(row.pk): row for row in self.rows().filter(pk__in=[k for k in wanted if k.isdigit()])}
        for pk, row in rows.items():
            typed = wanted[pk].strip()
            if not typed:
                continue
            try:
                minutes = int(typed) if typed.isdigit() else -1
                timekeeping.settle_overtime(row, minutes=minutes, actor=request.user)
                count += 1
            except ValidationError as exc:
                failed = True
                for message in exc.messages:
                    messages.error(request, f"{row.employee.full_name}, {row.on_date:%d %b}: {message}")
        if count:
            messages.success(request, _("%(n)s settled.") % {"n": count})
        if failed:
            return self.page(
                "hrm/overtime.html", {"rows": self.rows()[:200], "count": self.rows().count()}, status=400
            )
        return redirect("hrm:overtime")


# ----------------------------------------------------------------------- leave


class LeaveTable(ServerSideDataTableView):
    model = LeaveApplication
    permission_required = "hrm.view_leaveapplication"
    export_filename = "leave"
    default_order = ("-from_date", "-pk")
    columns = [
        DataTableColumn("employee", field="employee__full_name", title=_("Who")),
        DataTableColumn("department", field="employee__department__name", title=_("Department")),
        DataTableColumn("leave_type", field="leave_type__name", title=_("Kind")),
        DataTableColumn("from_date", title=_("From"), searchable=False),
        DataTableColumn("to_date", title=_("To"), searchable=False),
        DataTableColumn("days", title=_("Days"), searchable=False),
        badge_column(),
        open_column("hrm:leave"),
    ]

    def get_base_queryset(self):
        rows = LeaveApplication.objects.select_related("employee__department", "leave_type")
        return rows.filter(employee__branch=self.request.branch) if self.request.branch else rows

    def filter_queryset(self, queryset):
        show, today = self.request.GET.get("show"), timezone.localdate()
        if show == "today":
            return queryset.approved().touching(today, today)
        return queryset.filter(status=show) if show in LeaveStatus.values else queryset


class LeaveListView(HrMixin, ListPage):
    permission_required = "hrm.view_leaveapplication"
    page_title = _("Leave")
    active_menu = "hr_leave"
    table, data_url = LeaveTable, "hrm:leaves_data"
    filters = [
        ("", _("All")),
        ("asked", _("Waiting")),
        ("today", _("Away today")),
        ("approved", _("Approved")),
    ]
    add = (_("Write down leave"), "hrm:leave_add", "hrm.add_leaveapplication")


class LeaveAddView(HrMixin, FormPage):
    permission_required = "hrm.add_leaveapplication"
    page_title = _("Write down leave")
    active_menu, crumb = "hr_leave", (_("Leave"), "hrm:leaves")
    form_class, done = LeaveForForm, _("Saved. It still has to be approved.")

    def initial(self):
        return {"employee": self.request.GET.get("employee")}

    def save(self, form):
        return people.apply_for_leave(actor=self.request.user, **_leave_data(form.cleaned_data))


def _leave_data(data):
    data = dict(data)
    return {"employee": data.pop("employee"), **data} if "employee" in data else data


class LeaveView(SectionMixin, DashboardMixin, View):
    """One application. HR sees it, and so do the person and whoever they report to."""

    permission_required = ()
    section = (_("HR"), "hrm:home")
    section_permission = "hrm.view_employee"
    active_menu = "hr_leave"

    def has_permission(self):
        self.row = get_object_or_404(
            LeaveApplication.objects.select_related("employee__user", "leave_type", "asked_by", "decided_by"),
            pk=self.kwargs["pk"],
        )
        user, own = self.request.user, getattr(self.request.user, "employee", None)
        self.is_own = own is not None and own.pk == self.row.employee_id
        self.may_decide = people.may_decide(self.row, user)
        return self.is_own or self.may_decide or user.has_perm("hrm.view_leaveapplication")

    def respond(self, status=200):
        row = self.row
        standing = row.status in (LeaveStatus.ASKED, LeaveStatus.APPROVED)
        balance = next(
            (
                b
                for b in people.balances(row.employee, row.from_date.year)
                if b["type"].pk == row.leave_type_id
            ),
            None,
        )
        others = (
            LeaveApplication.objects.approved()
            .touching(row.from_date, row.to_date)
            .filter(employee__department=row.employee.department)
            .exclude(employee=row.employee)
            .select_related("employee", "leave_type")
        )
        return self.page(
            "hrm/leave.html",
            {
                "row": row,
                "page_title": row.employee.full_name,
                "balance": balance,
                "others": others if row.employee.department_id else [],
                "patients": people.booked_patients(row) if row.status == LeaveStatus.ASKED else 0,
                "may_decide": self.may_decide and row.status == LeaveStatus.ASKED,
                "may_cancel": standing
                and (self.may_decide or (self.is_own and row.status == LeaveStatus.ASKED)),
                "sees_person": self.request.user.has_perm("hrm.view_employee"),
            },
            status=status,
        )

    def get(self, request, pk):
        return self.respond()

    def post(self, request, pk):
        action, note = request.POST.get("action"), request.POST.get("note", "")
        try:
            if action in ("approve", "refuse") and self.may_decide:
                people.decide_leave(self.row, approve=action == "approve", note=note, actor=request.user)
            elif action == "cancel" and (
                self.may_decide or (self.is_own and self.row.status == LeaveStatus.ASKED)
            ):
                people.cancel_leave(self.row, reason=note, actor=request.user)
            else:
                raise PermissionDenied
        except ValidationError as exc:
            say(request, exc)
            return self.respond(status=400)
        messages.success(request, _("Saved."))
        return redirect(request.path)


class BalancesView(HrMixin, View):
    permission_required = "hrm.view_leaveapplication"
    page_title = _("Leave balances")
    active_menu = "hr_balances"

    def year(self):
        year, now = self.request.GET.get("year", ""), timezone.localdate().year
        return int(year) if year.isdigit() and 2000 <= int(year) <= now + 1 else now

    def get(self, request):
        year = self.year()
        today = timezone.localdate()
        staff = list(self.staff(today, today))
        rows = [(person, people.balances(person, year)) for person in staff]
        kinds = {
            row["type"].pk: row["type"] for _person, found in rows for row in found if row["type"].is_paid
        }
        table = [
            (person, [next((r for r in found if r["type"].pk == pk), None) for pk in kinds])
            for person, found in rows
        ]
        return self.page(
            "hrm/balances.html",
            {
                "year": year,
                "last_year": year - 1,
                "kinds": kinds.values(),
                "table": table,
                "departments": Department.objects.active().filter(**self.here()),
                "department": self.department(),
                "can_carry": request.user.has_perm("hrm.add_leaveadjustment") and year <= today.year,
            },
        )

    def post(self, request):
        if not request.user.has_perm("hrm.add_leaveadjustment"):
            raise PermissionDenied
        count = people.carry_over(request.tenant, self.year(), actor=request.user)
        messages.success(request, _("%(n)s balances brought over.") % {"n": count})
        return redirect(request.get_full_path())


# --------------------------------------------------------------------- reports


class ReportsView(HrMixin, View):
    permission_required = "hrm.report_employee"
    page_title = _("HR reports")
    active_menu = "hr_reports"

    def get(self, request):
        today = timezone.localdate()
        start = parse_day(request.GET.get("from")) or today.replace(month=1, day=1)
        end = parse_day(request.GET.get("to")) or today
        if end < start:
            start, end = end, start
        here = Employee.objects.here().filter(**self.here())
        everybody = Employee.objects.filter(**self.here())
        kinds = dict(EmploymentKind.choices)
        sees_pay = request.user.has_perm("hrm.view_payrollrun")
        loans = Loan.objects.owing().filter(
            **({"employee__branch": request.branch} if request.branch else {})
        )
        count = here.count()
        joined = everybody.filter(joined_on__range=(start, end))
        left = everybody.filter(left_on__range=(start, end))
        return self.page(
            "hrm/reports.html",
            {
                "start": start,
                "end": end,
                "head_count": count,
                "departments": here.order_by()
                .values("department__name")
                .annotate(n=Count("pk"))
                .order_by("-n", "department__name"),
                "kinds": [
                    (kinds[row["kind"]], row["n"])
                    for row in here.order_by().values("kind").annotate(n=Count("pk")).order_by("-n")
                ],
                "joined": joined.select_related("designation")[:50],
                "joined_count": joined.count(),
                "left": left.select_related("designation")[:50],
                "left_count": left.count(),
                "contracts": Contract.objects.ending().filter(employee__in=here),
                "documents": StaffDocument.objects.ending().filter(employee__in=here),
                "months": payroll.by_month(request.branch) if sees_pay else [],
                "sees_pay": sees_pay,
                "loans": (
                    loans.select_related("employee").prefetch_related("repayments")
                    if request.user.has_perm("hrm.view_loan")
                    else []
                ),
            },
        )


# ------------------------------------------------------------------ for everyone


class CheckView(LoginRequiredMixin, View):
    """Check oneself in or out. Only ever the person signed in, so no permission guards it."""

    def post(self, request):
        person = getattr(request.user, "employee", None)
        back = request.POST.get("next") or ""
        if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}):
            back = reverse("hrm:me")
        if person is None or not request.tenant.includes("hr"):
            messages.error(request, _("Your sign-in is not joined to a staff record yet."))
            return redirect(back)
        try:
            went = timekeeping.check(person)
        except HrError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect(back)
        at = timezone.localtime().strftime("%H:%M")
        if went == "in":
            messages.success(request, _("Checked in at %(time)s.") % {"time": at})
        else:
            messages.success(request, _("Checked out at %(time)s.") % {"time": at})
        return redirect(back)


class MeView(SectionMixin, DashboardMixin, View):
    """Anybody's own leave, attendance and payslips, and their team's leave to decide.

    No permission guards this: it only ever shows the person who is signed in.
    """

    permission_required = ()
    page_title = _("My attendance and pay")
    active_menu = "me"
    section = (_("My attendance and pay"), "hrm:me")

    def has_permission(self):
        return True

    def respond(self, form=None, status=200):
        person = getattr(self.request.user, "employee", None)
        context = {"breadcrumbs": [], "person": person, "clock": timekeeping.clock_card(self.request.user)}
        if person is not None:
            start, end = people.month_bounds(month_from(self.request))
            team = LeaveApplication.objects.waiting().filter(employee__manager=person)
            context |= {
                "month": start,
                "sheet": timekeeping.MonthSheet([person], start, end),
                "balances": people.balances(person),
                "leave": person.leave.select_related("leave_type")[:10],
                "slips": Payslip.objects.filter(employee=person)
                .exclude(run__status=RunStatus.DRAFT)
                .select_related("run")
                .order_by("-run__month")[:12],
                "loans": person.loans.owing().prefetch_related("repayments"),
                "team": team.select_related("employee", "leave_type"),
                "form": form or LeaveForm(**self.form_args()),
                "can_ask": person.works_on(timezone.localdate()),
            }
            context["days"] = list(
                zip(context["sheet"].days, context["sheet"].person(person)["days"], strict=True)
            )
        return self.page("hrm/me.html", context, status=status)

    def get(self, request):
        return self.respond()

    def post(self, request):
        person = getattr(request.user, "employee", None)
        if person is None:
            raise PermissionDenied
        form = LeaveForm(request.POST, **self.form_args())
        if form.is_valid():
            try:
                people.apply_for_leave(person, actor=request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("Asked for. You will see here when it is decided."))
                return redirect("hrm:me")
        return self.respond(form, status=400)
