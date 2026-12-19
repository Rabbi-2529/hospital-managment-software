"""Salary structures, loans, the payroll and payslips."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Sum
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardMixin
from apps.core.pages import ActionsView, FormPage, ListPage, SectionMixin, badge_column, open_column
from apps.masters.io import workbook_response
from apps.pharmacy.forms import line_data, lines_formset

from . import payroll
from .forms import (
    GiveForm,
    LoanForm,
    NoteForm,
    PayForm,
    RepayForm,
    RunForm,
    SlipLineForm,
    StructureForm,
    StructureLineForm,
)
from .models import Loan, LoanStatus, PayKind, PayrollRun, Payslip, RunStatus, SalaryStructure, StructureLine
from .views import HrMixin

# ------------------------------------------------------------------ structures


class StructureListView(HrMixin, View):
    permission_required = "hrm.view_salarystructure"
    page_title = _("Salary structures")
    active_menu = "hr_structures"

    def get(self, request):
        rows = SalaryStructure.objects.prefetch_related("lines__item").annotate(
            n=Count("salaries__employee", distinct=True)
        )
        return self.page("hrm/structures.html", {"rows": rows})


class StructureEditView(HrMixin, View):
    """The heading and its lines together. Nought of them is the basic and nothing else."""

    active_menu, crumb = "hr_structures", (_("Salary structures"), "hrm:structures")

    def get_permission_required(self):
        return ["hrm.change_salarystructure" if "pk" in self.kwargs else "hrm.add_salarystructure"]

    def row(self):
        pk = self.kwargs.get("pk")
        return get_object_or_404(SalaryStructure.objects.all(), pk=pk) if pk else None

    def lines(self, row, data=None):
        initial = None
        if data is None and row is not None:
            initial = [{"item": x.item_id, "value": x.value, "how": x.how} for x in row.lines.all()]
        made = lines_formset(StructureLineForm, extra=0 if initial else 1)
        return made(data, initial=initial, prefix="line", form_kwargs=self.form_args())

    def respond(self, form, formset, row, status=200):
        return self.page(
            "hrm/structure.html",
            {
                "form": form,
                "formset": formset,
                "row": row,
                "page_title": row.name if row else _("New salary structure"),
            },
            status=status,
        )

    def get(self, request, pk=None):
        row = self.row()
        return self.respond(StructureForm(instance=row, **self.form_args()), self.lines(row), row)

    def post(self, request, pk=None):
        row = self.row()
        form = StructureForm(request.POST, instance=row, **self.form_args())
        formset = self.lines(row, request.POST)
        if form.is_valid() and formset.is_valid():
            rows = line_data(formset, "item")
            items = [line["item"].pk for line in rows]
            if len(items) == len(set(items)):
                with transaction.atomic():
                    saved = form.save()
                    saved.lines.all().delete()
                    for line in rows:
                        StructureLine.objects.create(tenant=request.tenant, structure=saved, **line)
                messages.success(request, _("Saved."))
                return redirect("hrm:structures")
            form.add_error(None, _("The same pay item is on there twice."))
        return self.respond(form, formset, row, status=400)


# ----------------------------------------------------------------------- loans


class LoanTable(ServerSideDataTableView):
    model = Loan
    permission_required = "hrm.view_loan"
    export_filename = "staff-loans"
    default_order = ("-asked_at", "-pk")
    columns = [
        DataTableColumn("number", title=_("No.")),
        DataTableColumn("employee", field="employee__full_name", title=_("Who")),
        DataTableColumn("kind", title=_("Kind"), searchable=False, render=lambda x, _v: x.get_kind_display()),
        DataTableColumn("amount", title=_("Amount"), searchable=False, css_class="text-end"),
        DataTableColumn("instalment", title=_("A month"), searchable=False, css_class="text-end"),
        DataTableColumn(
            "left",
            title=_("Still owed"),
            searchable=False,
            orderable=False,
            css_class="text-end",
            render=lambda loan, _view: loan.left if loan.status == LoanStatus.GIVEN else "",
        ),
        badge_column(),
        open_column("hrm:loan"),
    ]

    def get_base_queryset(self):
        rows = Loan.objects.select_related("employee")
        return rows.filter(employee__branch=self.request.branch) if self.request.branch else rows

    def filter_queryset(self, queryset):
        show = self.request.GET.get("show")
        return queryset.filter(status=show) if show in LoanStatus.values else queryset


class LoanListView(HrMixin, ListPage):
    permission_required = "hrm.view_loan"
    page_title = _("Loans and advances")
    active_menu = "hr_loans"
    table, data_url = LoanTable, "hrm:loans_data"
    filters = [
        ("", _("All")),
        ("asked", _("To approve")),
        ("approved", _("To pay out")),
        ("given", _("Being paid back")),
    ]
    add = (_("Ask for a loan"), "hrm:loan_add", "hrm.add_loan")


class LoanAddView(HrMixin, FormPage):
    permission_required = "hrm.add_loan"
    page_title = _("Loan or advance")
    active_menu, crumb = "hr_loans", (_("Loans and advances"), "hrm:loans")
    form_class, done = LoanForm, _("Saved. It still has to be approved.")

    def initial(self):
        return {"employee": self.request.GET.get("employee"), "first_month": f"{timezone.localdate():%Y-%m}"}

    def save(self, form):
        data = dict(form.cleaned_data)
        return payroll.ask_for_loan(data.pop("employee"), actor=self.request.user, **data)


class LoanView(HrMixin, ActionsView):
    permission_required = "hrm.view_loan"
    active_menu, crumb = "hr_loans", (_("Loans and advances"), "hrm:loans")
    template = "hrm/loan.html"
    ACTIONS = {
        "approve": ("hrm.approve_loan", NoteForm, _("Approved. It can be paid out.")),
        "refuse": ("hrm.approve_loan", NoteForm, _("Refused.")),
        "give": ("hrm.pay_loan", GiveForm, _("Paid out.")),
        "repay": ("hrm.pay_loan", RepayForm, _("Repayment saved.")),
    }

    def find(self, pk):
        rows = Loan.objects.select_related("employee", "asked_by", "decided_by", "given_by", "mode")
        return get_object_or_404(rows, pk=pk)

    def context(self, loan):
        args, me = self.form_args(), self.request.user.pk
        return {
            "loan": loan,
            "page_title": loan.number,
            "is_mine": me in (loan.asked_by_id, loan.employee.user_id),
            "repayments": loan.repayments.select_related("payslip__run", "added_by"),
            "approve_form": NoteForm(**args),
            "give_form": GiveForm(initial={"mode": loan.employee.mode_id}, **args),
            "repay_form": RepayForm(**args),
        }

    def do_approve(self, loan, data):
        payroll.decide_loan(loan, approve=True, actor=self.request.user, **data)

    def do_refuse(self, loan, data):
        payroll.decide_loan(loan, approve=False, actor=self.request.user, **data)

    def do_give(self, loan, data):
        payroll.give_loan(loan, actor=self.request.user, **data)

    def do_repay(self, loan, data):
        payroll.repay(loan, actor=self.request.user, **data)


# --------------------------------------------------------------------- payroll


class RunListView(HrMixin, View):
    permission_required = "hrm.view_payrollrun"
    page_title = _("Payroll")
    active_menu = "hr_payroll"

    def respond(self, form=None, status=200):
        rows = PayrollRun.objects.select_related("branch").filter(**self.here())
        rows = rows.annotate(people=Count("slips"), net=Sum("slips__net")).order_by("-month", "branch__name")
        start = {"branch": self.likely_branch(), "month": f"{timezone.localdate():%Y-%m}"}
        return self.page(
            "hrm/runs.html",
            {
                "rows": rows[:60],
                "form": form or RunForm(initial=start, **self.form_args()),
                "can_start": self.request.user.has_perm("hrm.add_payrollrun"),
            },
            status=status,
        )

    def get(self, request):
        return self.respond()

    def post(self, request):
        if not request.user.has_perm("hrm.add_payrollrun"):
            return self.handle_no_permission()
        form = RunForm(request.POST, **self.form_args())
        if form.is_valid():
            try:
                run = payroll.start_run(actor=request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("Worked out. Check it before it is approved."))
                return redirect(run.get_absolute_url())
        return self.respond(form, status=400)


def _run(pk):
    return get_object_or_404(PayrollRun.objects.select_related("branch", "made_by", "approved_by"), pk=pk)


class RunView(HrMixin, ActionsView):
    permission_required = "hrm.view_payrollrun"
    active_menu, crumb = "hr_payroll", (_("Payroll"), "hrm:runs")
    template = "hrm/run.html"
    ACTIONS = {
        "again": ("hrm.change_payrollrun", None, _("Worked out again.")),
        "approve": ("hrm.approve_payrollrun", None, _("Approved. It can be paid.")),
        "back": ("hrm.approve_payrollrun", None, _("Open again.")),
        "pay": ("hrm.pay_payrollrun", PayForm, None),
    }

    def find(self, pk):
        return _run(pk)

    def context(self, run):
        slips = list(run.slips.select_related("employee", "mode"))
        return {
            "run": run,
            "page_title": str(run),
            "slips": slips,
            "total": payroll.totals(run),
            "unpaid_total": sum(slip.net for slip in slips if not slip.paid_on),
            "missing": payroll.without_salary(run) if run.status == RunStatus.DRAFT else [],
            "some_paid": any(slip.paid_on for slip in slips),
            "pay_form": PayForm(**self.form_args()),
            "ticked": self.request.POST.getlist("slip"),
        }

    def do_again(self, run, _post):
        payroll.work_out(run)

    def do_approve(self, run, _post):
        payroll.approve_run(run, actor=self.request.user)

    def do_back(self, run, _post):
        payroll.send_back(run)

    def do_pay(self, run, data):
        slips = [pk for pk in self.request.POST.getlist("slip") if pk.isdigit()]
        count, amount = payroll.pay(run, slips=slips, actor=self.request.user, **data)
        messages.success(self.request, _("%(n)s paid, %(amount)s in all.") % {"n": count, "amount": amount})


class BankFileView(HrMixin, View):
    """What to send the bank: who, which account, how much."""

    permission_required = "hrm.pay_payrollrun"

    def get(self, request, pk):
        run = _run(pk)
        if run.status == RunStatus.DRAFT:
            messages.error(request, _("Approve the payroll first. These figures can still change."))
            return redirect(run.get_absolute_url())
        # A spreadsheet and not a CSV: Excel would open the account number as 1.1E+11.
        return workbook_response(
            f"salaries-{run.month:%Y-%m}",
            [
                str(x)
                for x in (_("No."), _("Name"), _("Bank"), _("Account number"), _("Amount"), _("Payslip"))
            ],
            [
                [
                    slip.employee.number,
                    slip.employee.full_name,
                    slip.bank_name,
                    slip.bank_account,
                    slip.net,
                    slip.number,
                ]
                for slip in run.slips.select_related("employee").filter(net__gt=0).exclude(bank_account="")
            ],
        )


class RunPrintView(HrMixin, View):
    permission_required = "hrm.view_payrollrun"

    def get(self, request, pk):
        run = _run(pk)
        context = {
            "run": run,
            "slips": run.slips.select_related("employee", "mode"),
            "total": payroll.totals(run),
            "page_title": str(run),
        }
        return self.page("hrm/print/run.html", context)


def _slip_context(slip):
    lines = list(slip.lines.all())
    return {
        "slip": slip,
        "run": slip.run,
        "person": slip.employee,
        "added": [line for line in lines if line.kind == PayKind.EARNING],
        "off": [line for line in lines if line.kind == PayKind.DEDUCTION],
        "page_title": str(slip),
    }


class SlipView(HrMixin, ActionsView):
    permission_required = "hrm.view_payslip"
    active_menu, crumb = "hr_payroll", (_("Payroll"), "hrm:runs")
    template = "hrm/slip.html"
    ACTIONS = {
        "add": ("hrm.change_payrollrun", SlipLineForm, _("Added.")),
        "drop": ("hrm.change_payrollrun", None, _("Taken off.")),
    }

    def find(self, pk):
        rows = Payslip.objects.select_related("run__branch", "employee", "mode", "paid_by")
        return get_object_or_404(rows, pk=pk)

    def context(self, slip):
        return {
            **_slip_context(slip),
            "is_draft": slip.run.status == RunStatus.DRAFT,
            "loans": slip.employee.loans.owing(),
            "add_form": SlipLineForm(**self.form_args()),
        }

    def do_add(self, slip, data):
        payroll.add_line(slip, **data)

    def do_drop(self, slip, post):
        line = post.get("line", "")
        payroll.drop_line(slip, int(line) if line.isdigit() else 0)


class SlipPrintView(SectionMixin, DashboardMixin, View):
    """HR's copy, and the only payslip page the person it belongs to can open."""

    permission_required = ()

    def has_permission(self):
        rows = Payslip.objects.select_related("run__branch", "employee", "mode")
        self.slip = get_object_or_404(rows, pk=self.kwargs["pk"])
        if self.request.user.has_perm("hrm.view_payslip"):
            return True
        own = getattr(self.request.user, "employee", None)
        return own is not None and own.pk == self.slip.employee_id and self.slip.run.status != RunStatus.DRAFT

    def get(self, request, pk):
        return self.page("hrm/print/slip.html", _slip_context(self.slip))
