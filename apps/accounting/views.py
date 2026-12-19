"""The Accounts pages: where the money is, the chart, the journal, expenses and moves."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from apps.core.pages import SectionMixin
from apps.masters.models import DocumentSeries

from . import chart, posting, reports
from .forms import FundMoveForm, HeadingForm, JournalForm, JournalLines, MoneyEntryForm, PeriodForm
from .models import Account, AccountType, EntryKind, FundMove, JournalEntry, MoneyEntry

#: What wrote an entry, in words.
SOURCES = {
    "": _("Written by hand"),
    "bill": _("Bill"),
    "receipt": _("Payment received"),
    "deposit_use": _("Deposit used"),
    "refund": _("Refund"),
    "credit_note": _("Credit note"),
    "bill_write_off": _("Written off"),
    "settlement": _("Paid by an insurer"),
    "commission": _("Commission paid"),
    "pharmacy_sale": _("Pharmacy sale"),
    "pharmacy_return": _("Brought back to the pharmacy"),
    "pharmacy_due": _("Dues paid"),
    "customer_opening": _("Owed when they started"),
    "supplier_invoice": _("Supplier's bill"),
    "supplier_payment": _("Paid to a supplier"),
    "supplier_return": _("Sent back to a supplier"),
    "payslip": _("Salary"),
    "staff_loan": _("Staff loan"),
    "loan_repayment": _("Loan paid back"),
    "expense": _("Expense"),
    "income": _("Income"),
    "fund_move": _("Money moved"),
}


def source_name(entry):
    kind = entry.source_type.split(":")[0]
    if kind == "medicine_stock":
        return _("Medicine stock, the day")
    if kind == "supply_stock":
        return _("Storeroom, the day")
    return SOURCES.get(kind, entry.source_type)


class BooksMixin(SectionMixin):
    modules = ("accounting",)
    section = (_("Accounts"), "accounting:home")
    section_permission = "accounting.view_account"


class HomeView(BooksMixin, View):
    permission_required = "accounting.view_account"
    page_title = _("The books today")
    active_menu = "books"

    def get(self, request):
        today = timezone.localdate()
        income, spent, made = reports.profit(today.replace(day=1), today)
        found = {a.system_key: v for a, v in reports.balances() if a.system_key}
        owed_to = [
            (key, chart.system_label(key), found.get(key, 0))
            for key in ("patients_owe", "insurers_owe", "customers_owe", "staff_loans")
        ]
        we_owe = [
            (key, chart.system_label(key), found.get(key, 0))
            for key in ("suppliers_owed", "not_billed", "stores_owed", "tax", "deposits", "deductions")
        ]
        user = request.user
        return self.page(
            "accounting/home.html",
            {
                "money": [(a, v) for a, v in reports.money_held() if v or a.mode.is_active],
                "income": income,
                "spent": spent,
                "made": made,
                "owed_to": [row for row in owed_to if row[2]],
                "we_owe": [row for row in we_owe if row[2]],
                "recent": JournalEntry.objects.prefetch_related("lines")[:8],
                "can_expense": user.has_perm("accounting.add_moneyentry"),
                "can_move": user.has_perm("accounting.add_fundmove"),
                "can_journal": user.has_perm("accounting.add_journalentry"),
                "can_rebuild": user.has_perm("accounting.change_account"),
                "accounts": Account.objects.exists(),
            },
        )


class RebuildView(BooksMixin, View):
    permission_required = "accounting.change_account"
    active_menu = "books"

    def post(self, request):
        count = posting.rebuild(request.tenant)
        messages.success(request, _("The books are made afresh from %(n)s documents.") % {"n": count})
        return redirect("accounting:home")


class ChartView(BooksMixin, View):
    permission_required = "accounting.view_account"
    page_title = _("Chart of accounts")
    active_menu = "books_chart"

    def get(self, request):
        if not Account.objects.exists():
            chart.ensure_chart()
        found = reports.totals()
        groups = []
        for kind, label in AccountType.choices:
            rows = []
            for account in Account.objects.filter(type=kind).select_related("mode"):
                rows.append((account, reports.balance(account, *found.get(account.pk, (0, 0)))))
            groups.append((label, rows))
        return self.page(
            "accounting/chart.html",
            {"groups": groups, "can_add": request.user.has_perm("accounting.add_account")},
        )


class HeadingFormView(BooksMixin, View):
    active_menu = "books_chart"

    def row(self, pk):
        if pk is None:
            return Account(
                tenant=self.request.tenant, type=self.request.GET.get("type") or AccountType.EXPENSE
            )
        account = get_object_or_404(Account, pk=pk)
        if account.is_locked:
            raise PermissionDenied
        return account

    def get(self, request, pk=None):
        return self.respond(HeadingForm(instance=self.row(pk), **self.form_args()))

    def post(self, request, pk=None):
        form = HeadingForm(request.POST, instance=self.row(pk), **self.form_args())
        if form.is_valid():
            account = form.save()
            messages.success(request, _("%(name)s is saved.") % {"name": account.label})
            return redirect("accounting:chart")
        return self.respond(form, status=400)

    def respond(self, form, status=200):
        return self.page("core/form_page.html", {"form": form, "save_label": _("Save")}, status=status)


class HeadingAddView(HeadingFormView):
    permission_required = "accounting.add_account"
    page_title = _("New heading")


class HeadingEditView(HeadingFormView):
    permission_required = "accounting.change_account"
    page_title = _("Change a heading")


class AccountView(BooksMixin, View):
    permission_required = "accounting.view_account"
    active_menu = "books_chart"
    crumb = (_("Chart of accounts"), "accounting:chart")

    def get(self, request, pk):
        account = get_object_or_404(Account.objects.select_related("mode"), pk=pk)
        period = PeriodForm(request.GET or None)
        since, until = period.bounds()
        opening, rows, closing = reports.statement(account, since, until)
        return self.page(
            "accounting/account.html",
            {
                "page_title": str(account),
                "account": account,
                "period": period,
                "since": since,
                "until": until,
                "opening": opening,
                "rows": rows,
                "closing": closing,
            },
        )


class JournalView(BooksMixin, View):
    permission_required = "accounting.view_journalentry"
    page_title = _("Journal")
    active_menu = "books_journal"

    def get(self, request):
        period = PeriodForm(request.GET or None)
        since, until = period.bounds()
        entries = JournalEntry.objects.filter(date__range=(since, until)).prefetch_related(
            "lines__account__mode"
        )
        if request.GET.get("show") == "hand":
            entries = entries.filter(source_type="")
        page = Paginator(entries, 50).get_page(request.GET.get("page"))
        for entry in page:
            entry.source_name = source_name(entry)
        carried = request.GET.copy()
        carried.pop("page", None)
        return self.page(
            "accounting/journal.html",
            {
                "period": period,
                "page_obj": page,
                "carried": carried.urlencode(),
                "show": request.GET.get("show", ""),
                "can_add": request.user.has_perm("accounting.add_journalentry"),
            },
        )


class EntryView(BooksMixin, View):
    permission_required = "accounting.view_journalentry"
    active_menu = "books_journal"
    crumb = (_("Journal"), "accounting:journal")

    def get(self, request, pk):
        entry = get_object_or_404(JournalEntry.objects.prefetch_related("lines__account__mode"), pk=pk)
        entry.source_name = source_name(entry)
        return self.page("accounting/entry.html", {"page_title": entry.number, "entry": entry})


class JournalAddView(BooksMixin, View):
    permission_required = "accounting.add_journalentry"
    page_title = _("New journal entry")
    active_menu = "books_journal"
    crumb = (_("Journal"), "accounting:journal")

    def get(self, request):
        return self.respond(JournalForm(**self.form_args()), JournalLines(prefix="line"))

    def post(self, request):
        form, lines = JournalForm(request.POST, **self.form_args()), JournalLines(request.POST, prefix="line")
        if form.is_valid() and lines.is_valid():
            rows = [
                (row["account"], row.get("debit") or 0, row.get("credit") or 0)
                for row in lines.cleaned_data
                if row and row.get("account")
            ]
            try:
                entry = posting.post_by_hand(
                    day=form.cleaned_data["date"],
                    memo=form.cleaned_data["memo"],
                    lines=rows,
                    branch=request.branch,
                    user=request.user,
                )
            except posting.JournalError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, _("%(number)s is saved.") % {"number": entry.number})
                return redirect(entry.get_absolute_url())
        return self.respond(form, lines, status=400)

    def respond(self, form, lines, status=200):
        return self.page("accounting/journal_form.html", {"form": form, "lines": lines}, status=status)


class MoneyEntriesView(BooksMixin, View):
    permission_required = "accounting.view_moneyentry"
    page_title = _("Expenses and income")
    active_menu = "books_expenses"

    def get(self, request):
        period = PeriodForm(request.GET or None)
        since, until = period.bounds()
        show = request.GET.get("show", "")
        rows = MoneyEntry.objects.filter(date__range=(since, until)).select_related(
            "account__mode", "mode", "made_by"
        )
        if show in EntryKind.values:
            rows = rows.filter(kind=show)
        rows = list(rows[:500])
        spent = sum((r.amount for r in rows if r.kind == EntryKind.EXPENSE), 0)
        came = sum((r.amount for r in rows if r.kind == EntryKind.INCOME), 0)
        return self.page(
            "accounting/money_entries.html",
            {
                "period": period,
                "rows": rows,
                "show": show,
                "spent": spent,
                "came": came,
                "can_add": request.user.has_perm("accounting.add_moneyentry"),
            },
        )


class MoneyEntryAddView(BooksMixin, View):
    permission_required = "accounting.add_moneyentry"
    active_menu = "books_expenses"
    crumb = (_("Expenses and income"), "accounting:money")

    def kind(self):
        return EntryKind.INCOME if self.request.GET.get("kind") == EntryKind.INCOME else EntryKind.EXPENSE

    def form(self, data=None):
        entry = MoneyEntry(
            tenant=self.request.tenant, kind=self.kind(), date=timezone.localdate(), mode=chart.cash_mode()
        )
        return MoneyEntryForm(data, instance=entry, kind=self.kind(), **self.form_args())

    def get(self, request):
        if not Account.objects.exists():
            chart.ensure_chart()
        return self.respond(self.form())

    @transaction.atomic
    def post(self, request):
        form = self.form(request.POST)
        if form.is_valid():
            entry = form.save(commit=False)
            entry.branch, entry.made_by = request.branch, request.user
            entry.number = DocumentSeries.take(entry.kind, tenant=request.tenant, branch=request.branch)
            entry.save()
            messages.success(request, _("%(number)s is saved.") % {"number": entry.number})
            return redirect("accounting:money")
        return self.respond(form, status=400)

    def respond(self, form, status=200):
        title = _("Money in, not from a bill") if self.kind() == EntryKind.INCOME else _("An expense")
        return self.page(
            "core/form_page.html", {"form": form, "page_title": title, "save_label": _("Save")}, status=status
        )


class FundMovesView(BooksMixin, View):
    permission_required = "accounting.view_fundmove"
    page_title = _("Money moved")
    active_menu = "books_moves"

    def get(self, request):
        period = PeriodForm(request.GET or None)
        since, until = period.bounds()
        rows = FundMove.objects.filter(date__range=(since, until)).select_related(
            "from_mode", "to_mode", "made_by"
        )
        return self.page(
            "accounting/moves.html",
            {
                "period": period,
                "rows": rows[:500],
                "can_add": request.user.has_perm("accounting.add_fundmove"),
            },
        )


class FundMoveAddView(BooksMixin, View):
    permission_required = "accounting.add_fundmove"
    page_title = _("Move money")
    active_menu = "books_moves"
    crumb = (_("Money moved"), "accounting:moves")

    def form(self, data=None):
        move = FundMove(tenant=self.request.tenant, date=timezone.localdate())
        return FundMoveForm(data, instance=move, **self.form_args())

    def get(self, request):
        return self.respond(self.form())

    @transaction.atomic
    def post(self, request):
        form = self.form(request.POST)
        if form.is_valid():
            move = form.save(commit=False)
            move.branch, move.made_by = request.branch, request.user
            move.number = DocumentSeries.take("fund_move", tenant=request.tenant, branch=request.branch)
            move.save()
            messages.success(request, _("%(number)s is saved.") % {"number": move.number})
            return redirect("accounting:moves")
        return self.respond(form, status=400)

    def respond(self, form, status=200):
        return self.page("core/form_page.html", {"form": form, "save_label": _("Save")}, status=status)
