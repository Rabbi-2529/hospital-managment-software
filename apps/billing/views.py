"""The counter, the bills, the insurers and the day's takings.

A bill, a claim and a patient's account are each one page with many small forms on it.
`ActionsView` is the shape of all three: every button posts a name, the name says which
permission and which form it needs, and a refusal comes back on the same page with what
was typed still in the box.
"""

from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardPermissionMixin
from apps.ipd.services import current_admission
from apps.masters.models import Branch, Payer
from apps.patients.models import Patient
from apps.pharmacy.forms import line_data, lines_formset
from apps.pharmacy.views import _day, _say
from apps.staff.models import Doctor

from . import cash, charges, claims, commission, ledger, reports
from .charges import BillingError
from .forms import (
    AmountForm,
    AnswerForm,
    CashMoveForm,
    ClaimForm,
    CloseShiftForm,
    DiscountForm,
    DueNoteForm,
    FindPatientForm,
    NoteForm,
    OpenShiftForm,
    PackageForm,
    PackageItemForm,
    PayerNameForm,
    PayoutForm,
    PayRefundForm,
    PreauthForm,
    RefundForm,
    ServiceForm,
    SettlementForm,
    ShortfallForm,
    SubmitForm,
    WriteOffForm,
    parts_formset,
    save_package,
)
from .models import (
    Bill,
    BillLine,
    BillStatus,
    CashShift,
    Claim,
    ClaimStatus,
    CommissionPayout,
    CreditNote,
    DueNote,
    Package,
    Receipt,
    ReceiptKind,
    Refund,
    RefundStatus,
    Settlement,
)


def _amount(text):
    """Money typed into a table cell. Nothing typed is nothing; nonsense is refused."""
    text = (text or "").strip().replace(",", "")
    if not text:
        return Decimal(0)
    try:
        amount = Decimal(text)
    except InvalidOperation:
        amount = None
    if amount is None or not amount.is_finite() or amount < 0 or amount >= Decimal("1e12"):
        raise BillingError(_("%(text)s is not an amount.") % {"text": text[:20]})
    return amount


def _amounts(post, prefix):
    """{pk: amount} from boxes named prefix-<pk>."""
    found = {}
    for name, text in post.items():
        head, _sep, key = name.rpartition("-")
        if head == prefix and key.isdigit():
            found[int(key)] = _amount(text)
    return found


def _open(name):
    return DataTableColumn(
        "actions",
        searchable=False,
        orderable=False,
        title="",
        render=lambda o, v: reverse(name, kwargs={"pk": o.pk}),
    )


def _badge(css="status_class", title="State"):
    return DataTableColumn(
        "status",
        title=title,
        searchable=False,
        render=lambda o, v: {"label": o.get_status_display(), "css": getattr(o, css)},
    )


PATIENT = DataTableColumn("patient", field="patient__full_name", title="Patient")
MRN = DataTableColumn("mrn", field="patient__mrn", title="MRN")


class PagesMixin(DashboardPermissionMixin):
    active_menu = "billing"

    def branch(self):
        branch = self.request.branch or Branch.objects.usable().first()
        if branch is None:
            raise BillingError(_("Add a branch first."))
        return branch

    def here(self):
        """The branch being worked in, as a filter. Nothing when they work in all of them."""
        return {"branch": self.request.branch} if self.request.branch else {}

    def form_args(self):
        return {"tenant": self.request.tenant, "branch": self.request.branch, "actor": self.request.user}

    def page(self, template, context, status=200):
        title = context.get("page_title") or self.page_title
        crumbs = [{"label": _("Billing"), "url": reverse("billing:home")}, {"label": title}]
        context = {
            "active_menu": self.active_menu,
            "page_title": title,
            "breadcrumbs": crumbs,
            "shift": cash.current_shift(self.request.user),
            **context,
        }
        return render(self.request, template, context, status=status)


class ActionsView(PagesMixin, View):
    """One thing, and everything that can be done to it."""

    #: action: (permission, form class or None, what to say afterwards)
    ACTIONS = {}

    def find(self, pk):
        raise NotImplementedError

    def context(self, thing):
        raise NotImplementedError

    def form(self, name, thing, data=None):
        return self.ACTIONS[name][1](data, **self.form_args())

    def respond(self, thing, status=200, **extra):
        may = {name for name, (perm, *_rest) in self.ACTIONS.items() if self.request.user.has_perm(perm)}
        return self.page(self.template, {"may": may, **self.context(thing), **extra}, status=status)

    def get(self, request, pk):
        return self.respond(self.find(pk))

    def post(self, request, pk):
        thing, name = self.find(pk), request.POST.get("action") or ""
        if name not in self.ACTIONS:
            raise PermissionDenied
        perm, form_class, done = self.ACTIONS[name]
        if not request.user.has_perm(perm):
            raise PermissionDenied
        form = self.form(name, thing, request.POST) if form_class else None
        if form is None or form.is_valid():
            try:
                answer = getattr(self, f"do_{name}")(thing, form.cleaned_data if form else request.POST)
            except ValidationError as exc:
                if form is None:
                    _say(request, exc)
                    return self.respond(self.find(pk), status=400)
                form.add_error(None, exc)
            else:
                if done:
                    messages.success(request, done)
                return answer or redirect(request.path)
        return self.respond(self.find(pk), status=400, **{f"{name}_form": form, "opened": name})


class ListPage(PagesMixin, View):
    """A table page. The rows come from its data view."""

    template = ""

    def get(self, request):
        return self.page(self.template, {"show": request.GET.get("show", ""), **self.extra()})

    def extra(self):
        return {}


# ------------------------------------------------------------------- front desk


class HomeView(PagesMixin, View):
    permission_required = "billing.view_bill"
    page_title = _("Billing")

    def get(self, request):
        key = request.GET.get("patient") or ""
        if key.isdigit():
            return redirect("billing:account", pk=key)
        drafts = Bill.objects.filter(status=BillStatus.DRAFT, **self.here()).select_related("patient")
        waiting = charges.waiting_to_pay(branch=request.branch)
        people = Patient.objects.in_bulk([row["patient_id"] for row in waiting])
        for row in waiting:
            row["patient"] = people.get(row["patient_id"])
        return self.page(
            "billing/home.html",
            {
                "breadcrumbs": [],
                "find": FindPatientForm(**self.form_args()),
                "waiting": waiting,
                "drafts": list(drafts.order_by("-created_at")[:15]),
                "discounts": Bill.objects.waiting_for_approval().filter(**self.here()).count(),
                "refunds": Refund.objects.filter(status=RefundStatus.ASKED, **self.here()).count(),
                "to_pay_out": Refund.objects.filter(status=RefundStatus.APPROVED, **self.here()).count(),
                "claims_to_send": Claim.objects.to_send().count(),
                "late_claims": Claim.objects.unpaid().filter(due_on__lt=timezone.localdate()).count(),
                "figures": cash.shift_figures(shift) if (shift := cash.current_shift(request.user)) else None,
            },
        )


class AccountView(ActionsView):
    """One patient: what is not billed yet, what is owed, and what is held for them."""

    permission_required = "billing.view_bill"
    template = "billing/account.html"
    ACTIONS = {
        "bill": ("billing.add_bill", None, ""),
        "waive": ("billing.approve_bill", None, _("It will not be charged for.")),
        "deposit": ("billing.add_receipt", PayerNameForm, ""),
        "refund": ("billing.add_refund", RefundForm, _("Asked for. Somebody else has to approve it.")),
    }

    def find(self, pk):
        return get_object_or_404(Patient, pk=pk)

    def parts(self, data=None):
        return parts_formset(data, form_kwargs=self.form_args())

    def context(self, patient):
        bills = list(patient.bills.select_related("admission"))
        stay = current_admission(patient)
        return {
            "patient": patient,
            "page_title": patient.full_name,
            "unbilled": (rows := charges.unbilled_for(patient)),
            "unbilled_total": sum(row.amount for row in rows),
            "bills": bills,
            "owed": sum(bill.due for bill in bills if bill.is_issued and bill.due > 0),
            "stay": stay,
            "stay_bill": ledger.stay_bill(stay) if stay else None,
            "deposits": cash.deposits_held(patient),
            "claims": list(patient.claims.select_related("payer")),
            "policies": list(patient.policies.select_related("payer")),
            "refunds": list(patient.refunds.all()[:10]),
            "deposit_form": PayerNameForm(**self.form_args()),
            "parts": self.parts(),
            "refund_form": RefundForm(**self.form_args()),
        }

    def do_bill(self, patient, post):
        keys = post.getlist("charge")
        stay = current_admission(patient)
        bill = ledger.stay_bill(stay) if stay and "on_stay" in post else None
        if bill is None:
            bill = ledger.open_bill(patient, branch=self.branch(), actor=self.request.user)
        if keys:
            bill = ledger.add_charges(bill, keys, actor=self.request.user)
        return redirect("billing:bill", pk=bill.pk)

    def do_waive(self, patient, post):
        ledger.waive(patient, post.get("key", ""), reason=post.get("reason", ""), actor=self.request.user)

    def do_deposit(self, patient, data):
        receipt = cash.take_deposit(
            patient,
            _typed_parts(self.parts(self.request.POST)),
            branch=self.branch(),
            admission=current_admission(patient),
            actor=self.request.user,
            **data,
        )
        messages.success(
            self.request, _("%(n)s: %(amount)s held.") % {"n": receipt.number, "amount": receipt.amount}
        )
        return redirect("billing:receipt", pk=receipt.pk)

    def do_refund(self, patient, data):
        key = self.request.POST.get("deposit") or ""
        deposit = (
            Receipt.objects.deposits().filter(patient=patient, pk=int(key) if key.isdigit() else 0).first()
        )
        if deposit is None:
            raise BillingError(_("Choose which deposit."))
        refund = cash.ask_refund(deposit=deposit, actor=self.request.user, **data)
        return redirect("billing:refund", pk=refund.pk)

    def respond(self, thing, status=200, **extra):
        if extra.get("opened") == "deposit":
            extra["parts"] = self.parts(self.request.POST)
        return super().respond(thing, status, **extra)


def _typed_parts(formset):
    """The payment lines, or what is wrong with them."""
    if not formset.is_valid():
        wrong = [error for form in formset.forms for errors in form.errors.values() for error in errors]
        raise BillingError(wrong or [_("Check the payment lines.")])
    return line_data(formset, "mode")


class StatementPrintView(PagesMixin, TemplateView):
    template_name = "billing/print/statement.html"
    permission_required = "billing.view_bill"

    def get_context_data(self, **kwargs):
        patient = get_object_or_404(Patient, pk=self.kwargs["pk"])
        rows, balance = reports.statement(patient)
        return {
            **super().get_context_data(**kwargs),
            "patient": patient,
            "rows": rows,
            "balance": balance,
            "today": timezone.now(),
            "page_title": _("Statement"),
        }


# ------------------------------------------------------------------------ bills


class BillTable(ServerSideDataTableView):
    model = Bill
    permission_required = "billing.view_bill"
    export_filename = "bills"
    default_order = ("-created_at",)
    columns = [
        DataTableColumn("number", title="No."),
        DataTableColumn("created_at", title="Started", searchable=False),
        PATIENT,
        MRN,
        DataTableColumn("kind", title="For", searchable=False, render=lambda o, v: o.get_kind_display()),
        DataTableColumn("total", title="Total", searchable=False),
        DataTableColumn("paid", title="Paid", searchable=False),
        DataTableColumn("due", title="Owed", searchable=False),
        DataTableColumn(
            "state",
            field="status",
            title="State",
            searchable=False,
            orderable=False,
            render=lambda o, v: o.state,
        ),
        _open("billing:bill"),
    ]

    def get_base_queryset(self):
        rows = Bill.objects.select_related("patient")
        if self.request.branch:
            rows = rows.filter(branch=self.request.branch)
        show = self.request.GET.get("show")
        if show == "draft":
            return rows.filter(status=BillStatus.DRAFT)
        if show == "owing":
            return rows.owing()
        if show == "discount":
            return rows.waiting_for_approval()
        if show == "overpaid":
            return rows.filter(due__lt=0)
        return rows


class BillListView(ListPage):
    permission_required = "billing.view_bill"
    page_title = _("Bills")
    active_menu = "billing_bills"
    template = "billing/bill_list.html"


class BillView(ActionsView):
    permission_required = "billing.view_bill"
    active_menu = "billing_bills"
    template = "billing/bill.html"
    ACTIONS = {
        "charges": ("billing.add_bill", None, _("Added.")),
        "service": ("billing.add_bill", ServiceForm, _("Added.")),
        "remove": ("billing.add_bill", None, _("Taken off.")),
        "discount": ("billing.add_bill", DiscountForm, ""),
        "drop_discount": ("billing.add_bill", None, _("The discount is off.")),
        "approve": ("billing.approve_bill", None, _("Discount approved.")),
        "refuse": ("billing.approve_bill", None, _("Discount refused.")),
        "claim": ("billing.add_claim", ClaimForm, _("The insurer's part has been worked out.")),
        "issue": ("billing.add_bill", None, _("Issued.")),
        "discard": ("billing.add_bill", None, _("Thrown away. The charges can be billed again.")),
        "pay": ("billing.add_receipt", PayerNameForm, ""),
        "use_deposit": ("billing.add_receipt", None, _("The deposit has been used.")),
        "credit": ("billing.add_creditnote", None, _("Credit note written.")),
        "refund": ("billing.add_refund", RefundForm, _("Asked for. Somebody else has to approve it.")),
        "write_off": ("billing.writeoff_bill", WriteOffForm, _("Written off.")),
        "due_note": ("billing.add_duenote", DueNoteForm, _("Noted.")),
        "cancel": ("billing.cancel_bill", None, _("Cancelled. The charges can be billed again.")),
    }

    def find(self, pk):
        return get_object_or_404(
            Bill.objects.select_related("patient", "admission", "branch", "discount_reason"), pk=pk
        )

    @staticmethod
    def goes_on_by_itself(bill):
        """What was paid in for a stay is used the moment its bill is issued, so nobody is asked for it."""
        if not bill.is_draft or bill.admission_id is None:
            return 0
        return min(
            sum(row.left for row in cash.deposits_held(bill.patient, bill.admission)), max(bill.due, 0)
        )

    def parts(self, bill, data=None):
        first = None if data is not None else max(bill.due - self.goes_on_by_itself(bill), 0)
        return parts_formset(data, first=first, form_kwargs=self.form_args())

    def form(self, name, thing, data=None):
        if name == "claim":
            return ClaimForm(data, patient=thing.patient, **self.form_args())
        return super().form(name, thing, data)

    def context(self, bill):
        lines = list(
            bill.lines.select_related("service", "package", "doctor__user").order_by("charged_on", "pk")
        )
        context = {
            "bill": bill,
            "page_title": str(bill),
            "lines": lines,
            "ward_lines": ledger.from_the_ward(bill) if bill.is_draft else set(),
            "deposit_first": self.goes_on_by_itself(bill),
            "receipts": list(bill.receipts.prefetch_related("parts__mode").select_related("taken_by")),
            "deposit_uses": list(bill.deposit_uses.filter(undone_at__isnull=True).select_related("deposit")),
            "refunds": list(bill.refunds.select_related("asked_by")),
            "notes": list(bill.credit_notes.select_related("written_by").prefetch_related("lines__line")),
            "write_offs": list(bill.write_offs.select_related("written_by")),
            "due_notes": list(bill.due_notes.select_related("written_by")),
            "claims": list(bill.claims.select_related("payer")),
            "held": (held := sum(row.left for row in cash.deposits_held(bill.patient))),
        }
        args = self.form_args()
        if bill.status != BillStatus.CANCELLED and (bill.due > 0 or bill.is_draft):
            context |= {"pay_form": PayerNameForm(**args), "parts": self.parts(bill)}
        if bill.is_draft:
            waiting = bill.discount_state == "waiting"
            context |= {
                "unbilled": charges.unbilled_for(bill.patient),
                "service_form": ServiceForm(**args),
                "discount_form": DiscountForm(**args),
                "claim_form": self.form("claim", bill) if not bill.claims.live().exists() else None,
                "policies": bill.patient.policies.filter(payer__isnull=False).exists(),
                "can_issue": bool(lines) and not waiting and bill.total >= 0,
            }
        elif bill.is_issued:
            gone = charges.cancelled_sources([line.source_key for line in lines if line.left_to_credit > 0])
            for line in lines:
                line.called_off = line.source_key in gone
            most = cash.refundable(bill=bill)
            context |= {
                "called_off": bool(gone),
                "can_use_deposit": held > 0 and bill.due > 0,
                "refundable": most,
                "refund_form": RefundForm(initial={"amount": most}, **args) if most > 0 else None,
                "write_off_form": (
                    WriteOffForm(initial={"amount": bill.due}, **args) if bill.due > 0 else None
                ),
                "due_note_form": DueNoteForm(**args) if bill.due > 0 else None,
            }
        return context

    def respond(self, thing, status=200, **extra):
        if extra.get("opened") == "pay":
            extra["parts"] = self.parts(thing, self.request.POST)
        return super().respond(thing, status, **extra)

    def do_charges(self, bill, post):
        ledger.add_charges(bill, post.getlist("charge"), actor=self.request.user)

    def do_service(self, bill, data):
        ledger.add_service(bill, actor=self.request.user, **data)

    def do_remove(self, bill, post):
        key = post.get("line") or ""
        line = get_object_or_404(BillLine, bill=bill, pk=int(key) if key.isdigit() else 0)
        ledger.remove_line(line, actor=self.request.user)

    def do_discount(self, bill, data):
        bill = ledger.ask_discount(bill, actor=self.request.user, **data)
        waiting = bill.discount_state == "waiting"
        messages.success(
            self.request, _("Asked for. Somebody has to approve it.") if waiting else _("Discount given.")
        )

    def do_drop_discount(self, bill, _post):
        ledger.drop_discount(bill)

    def do_approve(self, bill, _post):
        ledger.decide_discount(bill, approve=True, actor=self.request.user)

    def do_refuse(self, bill, _post):
        ledger.decide_discount(bill, approve=False, actor=self.request.user)

    def do_claim(self, bill, data):
        claims.open_claim(data["policy"], bill=bill, amount=data["amount"], actor=self.request.user)

    def do_issue(self, bill, _post):
        ledger.issue(bill, actor=self.request.user)

    def do_discard(self, bill, _post):
        patient = bill.patient_id
        ledger.discard_draft(bill)
        return redirect("billing:account", pk=patient)

    def do_pay(self, bill, data):
        parts = _typed_parts(self.parts(bill, self.request.POST))
        receipt = cash.take_payment(bill, parts, actor=self.request.user, **data)
        messages.success(
            self.request, _("%(n)s: %(amount)s taken.") % {"n": receipt.number, "amount": receipt.amount}
        )
        return redirect("billing:receipt", pk=receipt.pk)

    def do_use_deposit(self, bill, _post):
        cash.use_deposits(bill, actor=self.request.user)

    def do_credit(self, bill, post):
        ledger.credit(bill, _amounts(post, "credit"), reason=post.get("reason", ""), actor=self.request.user)

    def do_refund(self, bill, data):
        refund = cash.ask_refund(bill=bill, actor=self.request.user, **data)
        return redirect("billing:refund", pk=refund.pk)

    def do_write_off(self, bill, data):
        ledger.write_off(bill, actor=self.request.user, **data)

    def do_due_note(self, bill, data):
        DueNote.objects.create(tenant=bill.tenant, bill=bill, written_by=self.request.user, **data)

    def do_cancel(self, bill, post):
        ledger.cancel(bill, reason=post.get("reason", ""), actor=self.request.user)


def bill_sheet(bill):
    """What the printed bill needs. The patient portal prints the same one."""
    groups = {}
    for line in bill.lines.select_related("package"):
        group = groups.setdefault(
            line.kind, {"label": line.get_kind_display(), "lines": [], "total": Decimal(0)}
        )
        group["lines"].append(line)
        group["total"] += line.amount
    return {
        "bill": bill,
        "groups": list(groups.values()),
        "receipts": list(bill.receipts.standing().prefetch_related("parts__mode")),
        "deposit_uses": list(bill.deposit_uses.filter(undone_at__isnull=True).select_related("deposit")),
        "claim": bill.claims.live().select_related("payer", "policy").first(),
        "page_title": str(bill),
    }


class BillPrintView(PagesMixin, TemplateView):
    template_name = "billing/print/bill.html"
    permission_required = "billing.view_bill"

    def get_context_data(self, **kwargs):
        bill = get_object_or_404(
            Bill.objects.select_related("patient", "admission", "issued_by"), pk=self.kwargs["pk"]
        )
        return {**super().get_context_data(**kwargs), **bill_sheet(bill)}


# --------------------------------------------------------------------- receipts


class ReceiptTable(ServerSideDataTableView):
    model = Receipt
    permission_required = "billing.view_receipt"
    export_filename = "receipts"
    default_order = ("-taken_at",)
    columns = [
        DataTableColumn("number", title="No."),
        DataTableColumn("taken_at", title="When", searchable=False),
        PATIENT,
        MRN,
        DataTableColumn("bill", field="bill__number", title="Bill"),
        DataTableColumn(
            "how",
            title="Paid by",
            searchable=False,
            orderable=False,
            render=lambda o, v: ", ".join(str(part.mode) for part in o.parts.all()),
        ),
        DataTableColumn("amount", title="Amount", searchable=False),
        DataTableColumn("taken_by", field="taken_by__full_name", title="Taken by"),
        DataTableColumn(
            "status",
            field="voided_at",
            title="State",
            searchable=False,
            render=lambda o, v: v.state(o),
        ),
        _open("billing:receipt"),
    ]

    @staticmethod
    def state(row):
        if row.voided_at:
            return {"label": _("Struck out"), "css": "badge-muted"}
        return {"label": row.get_kind_display(), "css": "badge-success"}

    def get_base_queryset(self):
        rows = Receipt.objects.select_related("patient", "bill", "taken_by").prefetch_related("parts__mode")
        if self.request.branch:
            rows = rows.filter(branch=self.request.branch)
        if self.request.GET.get("show") == "deposits":
            return rows.filter(kind=ReceiptKind.DEPOSIT)
        return rows


class ReceiptListView(ListPage):
    permission_required = "billing.view_receipt"
    page_title = _("Receipts")
    active_menu = "billing_receipts"
    template = "billing/receipt_list.html"


class ReceiptView(ActionsView):
    permission_required = "billing.view_receipt"
    active_menu = "billing_receipts"
    template = "billing/receipt.html"
    ACTIONS = {"void": ("billing.void_receipt", None, _("Struck out."))}

    def find(self, pk):
        rows = Receipt.objects.select_related(
            "patient", "bill", "taken_by", "shift", "voided_by", "admission"
        )
        return get_object_or_404(rows.prefetch_related("parts__mode", "uses__bill", "refunds"), pk=pk)

    def context(self, receipt):
        return {
            "receipt": receipt,
            "page_title": receipt.number,
            "can_void": not receipt.voided_at
            and receipt.shift is not None
            and receipt.shift.is_open
            and not receipt.used,
        }

    def do_void(self, receipt, post):
        cash.void_receipt(receipt, reason=post.get("reason", ""), actor=self.request.user)


class ReceiptPrintView(PagesMixin, TemplateView):
    template_name = "billing/print/receipt.html"
    permission_required = "billing.view_receipt"

    def get_context_data(self, **kwargs):
        receipt = get_object_or_404(
            Receipt.objects.select_related("patient", "bill", "taken_by").prefetch_related("parts__mode"),
            pk=self.kwargs["pk"],
        )
        return {**super().get_context_data(**kwargs), "receipt": receipt, "page_title": receipt.number}


# ------------------------------------------------------- refunds and credit notes


class RefundTable(ServerSideDataTableView):
    model = Refund
    permission_required = "billing.view_refund"
    export_filename = "refunds"
    default_order = ("-asked_at",)
    columns = [
        DataTableColumn("number", title="No."),
        DataTableColumn("asked_at", title="Asked", searchable=False),
        PATIENT,
        DataTableColumn("reason", title="Why"),
        DataTableColumn("amount", title="Amount", searchable=False),
        DataTableColumn("asked_by", field="asked_by__full_name", title="By"),
        DataTableColumn("paid_at", title="Paid out", searchable=False),
        _badge(),
        _open("billing:refund"),
    ]

    def get_base_queryset(self):
        rows = Refund.objects.select_related("patient", "asked_by")
        if self.request.branch:
            rows = rows.filter(branch=self.request.branch)
        show = self.request.GET.get("show")
        return rows.filter(status=show) if show in RefundStatus.values else rows


class RefundListView(ListPage):
    permission_required = "billing.view_refund"
    page_title = _("Refunds")
    active_menu = "billing_refunds"
    template = "billing/refund_list.html"


class RefundView(ActionsView):
    permission_required = "billing.view_refund"
    active_menu = "billing_refunds"
    template = "billing/refund.html"
    ACTIONS = {
        "approve": ("billing.approve_refund", None, _("Approved. The counter can pay it.")),
        "refuse": ("billing.approve_refund", None, _("Refused.")),
        "pay": ("billing.pay_refund", PayRefundForm, _("Paid out.")),
    }

    def find(self, pk):
        rows = Refund.objects.select_related(
            "patient", "bill", "deposit", "asked_by", "decided_by", "paid_by", "mode"
        )
        return get_object_or_404(rows, pk=pk)

    def context(self, refund):
        return {
            "refund": refund,
            "page_title": refund.number,
            "is_mine": refund.asked_by_id == self.request.user.pk,
            "pay_form": PayRefundForm(**self.form_args()),
        }

    def decide(self, refund, post, approve):
        cash.decide_refund(refund, approve=approve, note=post.get("note", ""), actor=self.request.user)

    def do_approve(self, refund, post):
        self.decide(refund, post, True)

    def do_refuse(self, refund, post):
        self.decide(refund, post, False)

    def do_pay(self, refund, data):
        cash.pay_refund(refund, actor=self.request.user, **data)


class RefundPrintView(PagesMixin, TemplateView):
    template_name = "billing/print/refund.html"
    permission_required = "billing.view_refund"

    def get_context_data(self, **kwargs):
        rows = Refund.objects.select_related("patient", "bill", "deposit", "decided_by", "paid_by", "mode")
        refund = get_object_or_404(rows, pk=self.kwargs["pk"])
        return {**super().get_context_data(**kwargs), "refund": refund, "page_title": refund.number}


class CreditNoteTable(ServerSideDataTableView):
    model = CreditNote
    permission_required = "billing.view_creditnote"
    export_filename = "credit-notes"
    default_order = ("-written_at",)
    columns = [
        DataTableColumn("number", title="No."),
        DataTableColumn("written_at", title="When", searchable=False),
        DataTableColumn("bill", field="bill__number", title="Bill"),
        DataTableColumn("patient", field="bill__patient__full_name", title="Patient"),
        DataTableColumn("reason", title="Why"),
        DataTableColumn("amount", title="Amount", searchable=False),
        DataTableColumn("written_by", field="written_by__full_name", title="By"),
        _open("billing:credit_note_print"),
    ]

    def get_base_queryset(self):
        rows = CreditNote.objects.select_related("bill__patient", "written_by")
        return rows.filter(bill__branch=self.request.branch) if self.request.branch else rows


class CreditNoteListView(ListPage):
    permission_required = "billing.view_creditnote"
    page_title = _("Credit notes")
    active_menu = "billing_credits"
    template = "billing/credit_list.html"


class CreditNotePrintView(PagesMixin, TemplateView):
    template_name = "billing/print/credit_note.html"
    permission_required = "billing.view_creditnote"

    def get_context_data(self, **kwargs):
        rows = CreditNote.objects.select_related("bill__patient", "written_by").prefetch_related(
            "lines__line"
        )
        note = get_object_or_404(rows, pk=self.kwargs["pk"])
        return {**super().get_context_data(**kwargs), "note": note, "page_title": note.number}


# ---------------------------------------------------------------- claims, payers


class ClaimTable(ServerSideDataTableView):
    model = Claim
    permission_required = "billing.view_claim"
    export_filename = "claims"
    default_order = ("-created_at",)
    columns = [
        DataTableColumn("number", title="No."),
        PATIENT,
        DataTableColumn("payer", field="payer__name", title="Payer"),
        DataTableColumn("bill", field="bill__number", title="Bill"),
        DataTableColumn("claimed", title="Claimed", searchable=False),
        DataTableColumn("settled", title="Paid", searchable=False),
        DataTableColumn(
            "balance", title="Owed", searchable=False, orderable=False, render=lambda o, v: str(o.balance)
        ),
        DataTableColumn("due_on", title="Pay by", searchable=False),
        _badge(),
        _open("billing:claim"),
    ]

    def get_base_queryset(self):
        rows = Claim.objects.select_related("patient", "payer", "bill")
        show = self.request.GET.get("show")
        if show == "late":
            return rows.unpaid().filter(due_on__lt=timezone.localdate())
        if show == "prepare":
            return rows.to_send()
        return rows.filter(status=show) if show in ClaimStatus.values else rows


class ClaimListView(ListPage):
    permission_required = "billing.view_claim"
    page_title = _("Insurance claims")
    active_menu = "billing_claims"
    template = "billing/claim_list.html"

    def extra(self):
        return {"owed": reports.owed_by_payers()}


class ClaimView(ActionsView):
    permission_required = "billing.view_claim"
    active_menu = "billing_claims"
    template = "billing/claim.html"
    ACTIONS = {
        "amount": ("billing.change_claim", AmountForm, _("Saved.")),
        "preauth": ("billing.change_claim", PreauthForm, _("Noted. Write down their answer when it comes.")),
        "answer": ("billing.change_claim", AnswerForm, _("Saved.")),
        "submit": ("billing.change_claim", SubmitForm, _("Marked as sent.")),
        "query": ("billing.change_claim", NoteForm, _("Noted.")),
        "reject": ("billing.change_claim", NoteForm, _("The patient now owes the whole bill.")),
        "withdraw": ("billing.change_claim", None, _("Withdrawn. The patient owes the whole bill.")),
        "shortfall": ("billing.change_claim", ShortfallForm, _("Saved.")),
    }

    def find(self, pk):
        return get_object_or_404(
            Claim.objects.select_related("patient", "payer", "policy", "bill", "admission"), pk=pk
        )

    def context(self, claim):
        args, status = self.form_args(), claim.status
        early = claim.is_live and not claim.submitted_on
        sent = status in (ClaimStatus.SUBMITTED, ClaimStatus.QUERIED)
        ready = claim.bill is not None and claim.bill.is_issued
        asking = {"amount": claim.claimed or None}
        day = timezone.localtime(claim.admission.admitted_at).date() if claim.admission else None
        return {
            "claim": claim,
            "page_title": claim.number,
            "events": list(claim.events.select_related("by")),
            "settlements": list(claim.settlements.select_related("settlement")),
            "cover": claims.cover_for(claim.policy, claim.bill.net if claim.bill else 0, on=day, claim=claim),
            "used": claims.used_so_far(claim.policy, leaving_out=claim),
            "amount_form": AmountForm(initial=asking, **args) if early and claim.bill else None,
            "preauth_form": PreauthForm(initial=asking, **args) if early else None,
            "answer_form": AnswerForm(**args) if status == ClaimStatus.PREAUTH else None,
            "submit_form": (
                SubmitForm(**args)
                if ready and status in (ClaimStatus.OPEN, ClaimStatus.AUTHORISED, ClaimStatus.QUERIED)
                else None
            ),
            "query_form": NoteForm(**args) if status == ClaimStatus.SUBMITTED else None,
            "reject_form": NoteForm(**args) if sent and not claim.settled else None,
            "shortfall_form": ShortfallForm(**args) if sent else None,
            "can_withdraw": early,
        }

    def do_amount(self, claim, data):
        claims.set_amount(claim, data["amount"], actor=self.request.user)

    def do_preauth(self, claim, data):
        claims.ask_preauth(claim, actor=self.request.user, **data)

    def do_answer(self, claim, data):
        claims.preauth_answer(claim, actor=self.request.user, **data)

    def do_submit(self, claim, data):
        claims.submit(claim, actor=self.request.user, **data)

    def do_query(self, claim, data):
        claims.query(claim, actor=self.request.user, **data)

    def do_reject(self, claim, data):
        claims.reject(claim, actor=self.request.user, **data)

    def do_withdraw(self, claim, _post):
        claims.withdraw(claim, actor=self.request.user)

    def do_shortfall(self, claim, data):
        claims.shortfall(claim, actor=self.request.user, **data)


class StayClaimView(PagesMixin, View):
    """Open a claim for somebody just admitted, so pre-authorisation can start today."""

    permission_required = "billing.add_claim"
    page_title = _("Insurance for this stay")
    active_menu = "billing_claims"

    def stay(self, pk):
        from apps.ipd.models import Admission

        return get_object_or_404(Admission.objects.select_related("patient"), pk=pk)

    def respond(self, stay, form, status=200):
        policies = list(stay.patient.policies.select_related("payer"))
        return self.page(
            "billing/stay_claim.html", {"stay": stay, "form": form, "policies": policies}, status
        )

    def make(self, stay, data=None):
        return ClaimForm(data, patient=stay.patient, has_bill=False, **self.form_args())

    def get(self, request, pk):
        stay = self.stay(pk)
        claim = stay.claims.live().first()
        return redirect(claim) if claim else self.respond(stay, self.make(stay))

    def post(self, request, pk):
        stay = self.stay(pk)
        form = self.make(stay, request.POST)
        if form.is_valid():
            try:
                bill = ledger.stay_bill(stay)
                claim = claims.open_claim(
                    form.cleaned_data["policy"], admission=stay, bill=bill, actor=request.user
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                return redirect(claim)
        return self.respond(stay, form, status=400)


class ClaimPrintView(PagesMixin, TemplateView):
    template_name = "billing/print/claim.html"
    permission_required = "billing.view_claim"

    def get_context_data(self, **kwargs):
        rows = Claim.objects.select_related("patient", "payer", "policy", "bill", "admission")
        claim = get_object_or_404(rows, pk=self.kwargs["pk"])
        return {**super().get_context_data(**kwargs), "claim": claim, "page_title": claim.number}


class SettlementListView(PagesMixin, View):
    permission_required = "billing.view_settlement"
    page_title = _("Payments from insurers")
    active_menu = "billing_claims"

    def get(self, request):
        rows = Settlement.objects.select_related("payer", "mode", "entered_by").prefetch_related(
            "lines__claim"
        )
        return self.page(
            "billing/settlement_list.html",
            {"rows": list(rows[:200]), "payers": list(Payer.objects.active())},
        )


class SettlementAddView(PagesMixin, View):
    permission_required = "billing.add_settlement"
    page_title = _("Enter a payment from an insurer")
    active_menu = "billing_claims"

    def respond(self, payer, form, status=200):
        waiting = [
            claim
            for claim in Claim.objects.unpaid().filter(payer=payer).select_related("patient", "bill")
            if claim.balance > 0
        ]
        for claim in waiting:
            claim.typed = self.request.POST.get(f"claim-{claim.pk}", "")
        return self.page(
            "billing/settlement_form.html", {"payer": payer, "form": form, "waiting": waiting}, status
        )

    def get(self, request, pk):
        return self.respond(get_object_or_404(Payer, pk=pk), SettlementForm(**self.form_args()))

    def post(self, request, pk):
        payer = get_object_or_404(Payer, pk=pk)
        form = SettlementForm(request.POST, **self.form_args())
        if form.is_valid():
            try:
                row = claims.settle(
                    payer, _amounts(request.POST, "claim"), actor=request.user, **form.cleaned_data
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(
                    request, _("%(n)s saved: %(amount)s.") % {"n": row.number, "amount": row.amount}
                )
                return redirect("billing:settlements")
        return self.respond(payer, form, status=400)


# --------------------------------------------------------------------- counters


class MyShiftView(PagesMixin, View):
    """Open the counter, or go to the one already open."""

    permission_required = "billing.add_cashshift"
    page_title = _("Open your counter")
    active_menu = "billing_shift"

    def get(self, request):
        shift = cash.current_shift(request.user)
        if shift is not None:
            return redirect(shift)
        last = CashShift.objects.filter(user=request.user).first()
        form = OpenShiftForm(initial={"counter": last.counter} if last else None, **self.form_args())
        return self.page("billing/shift_open.html", {"form": form, "last": last})

    def post(self, request):
        form = OpenShiftForm(request.POST, **self.form_args())
        if form.is_valid():
            try:
                cash.open_shift(user=request.user, branch=self.branch(), **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("Your counter is open."))
                return redirect("billing:home")
        return self.page("billing/shift_open.html", {"form": form}, status=400)


class ShiftTable(ServerSideDataTableView):
    model = CashShift
    permission_required = "billing.view_cashshift"
    export_filename = "counters"
    default_order = ("-opened_at",)
    columns = [
        DataTableColumn("number", title="No."),
        DataTableColumn("user", field="user__full_name", title="Who"),
        DataTableColumn("counter", title="Counter"),
        DataTableColumn("opened_at", title="Opened", searchable=False),
        DataTableColumn("closed_at", title="Closed", searchable=False),
        DataTableColumn("expected_cash", title="Should hold", searchable=False),
        DataTableColumn("counted_cash", title="Held", searchable=False),
        DataTableColumn(
            "status", field="checked_at", title="State", searchable=False, render=lambda o, v: v.state(o)
        ),
        _open("billing:shift"),
    ]

    @staticmethod
    def state(row):
        if row.is_open:
            return {"label": _("Open"), "css": "badge-info"}
        if row.difference:
            label = _("Over by %(n)s") if row.difference > 0 else _("Short by %(n)s")
            return {"label": label % {"n": abs(row.difference)}, "css": "badge-danger"}
        if row.checked_at:
            return {"label": _("Checked"), "css": "badge-success"}
        return {"label": _("To be checked"), "css": "badge-warning"}

    def get_base_queryset(self):
        rows = CashShift.objects.select_related("user")
        if not _sees_every_counter(self.request.user):
            rows = rows.filter(user=self.request.user)
        if self.request.branch:
            rows = rows.filter(branch=self.request.branch)
        if self.request.GET.get("show") == "check":
            return rows.filter(closed_at__isnull=False, checked_at__isnull=True)
        return rows


def _sees_every_counter(user):
    return user.has_perm("billing.check_cashshift") or user.has_perm("billing.report_bill")


class ShiftListView(ListPage):
    permission_required = "billing.view_cashshift"
    page_title = _("Counters")
    active_menu = "billing_shifts"
    template = "billing/shift_list.html"


class ShiftView(ActionsView):
    permission_required = "billing.view_cashshift"
    active_menu = "billing_shift"
    template = "billing/shift.html"
    ACTIONS = {
        "move": ("billing.add_cashshift", CashMoveForm, _("Saved.")),
        "close": ("billing.add_cashshift", CloseShiftForm, _("Closed.")),
        "check": ("billing.check_cashshift", None, _("Checked.")),
    }

    def find(self, pk):
        shift = get_object_or_404(CashShift.objects.select_related("user", "checked_by", "branch"), pk=pk)
        if shift.user_id != self.request.user.pk and not _sees_every_counter(self.request.user):
            raise PermissionDenied
        return shift

    def context(self, shift):
        mine = shift.user_id == self.request.user.pk
        return {
            # The page's own counter, not whichever one the reader has open.
            "counter": shift,
            "page_title": shift.number,
            "figures": cash.shift_figures(shift),
            "moves": list(shift.moves.select_related("moved_by")),
            "receipts": list(shift.receipts.select_related("patient").prefetch_related("parts__mode")),
            "refunds": list(shift.refunds.select_related("patient", "mode")),
            "mine": mine,
            "move_form": CashMoveForm(**self.form_args()),
            "close_form": CloseShiftForm(**self.form_args()),
        }

    def _own(self, shift):
        if shift.user_id != self.request.user.pk:
            raise BillingError(_("That is somebody else's counter."))

    def do_move(self, shift, data):
        self._own(shift)
        sign = 1 if data.pop("way") == CashMoveForm.IN else -1
        cash.move_cash(shift, amount=sign * data.pop("amount"), actor=self.request.user, **data)

    def do_close(self, shift, data):
        self._own(shift)
        cash.close_shift(shift, actor=self.request.user, **data)

    def do_check(self, shift, _post):
        cash.check_shift(shift, actor=self.request.user)


class ShiftPrintView(PagesMixin, TemplateView):
    template_name = "billing/print/shift.html"
    permission_required = "billing.view_cashshift"

    def get_context_data(self, **kwargs):
        shift = get_object_or_404(
            CashShift.objects.select_related("user", "checked_by"), pk=self.kwargs["pk"]
        )
        if shift.user_id != self.request.user.pk and not _sees_every_counter(self.request.user):
            raise PermissionDenied
        return {
            **super().get_context_data(**kwargs),
            "counter": shift,
            "figures": cash.shift_figures(shift),
            "moves": list(shift.moves.all()),
            "page_title": shift.number,
        }


# ---------------------------------------------------------------------- reports


class CollectionsView(PagesMixin, View):
    permission_required = "billing.report_bill"
    page_title = _("Daily collection")
    active_menu = "billing_collections"
    template = "billing/collections.html"

    def get(self, request):
        start = _day(request.GET.get("from"))
        end = max(_day(request.GET.get("to"), start), start)
        end = min(end, start + timedelta(days=366))
        return self.page(
            self.template,
            {"start": start, "end": end, "book": reports.collections(start, end, request.branch)},
        )


class CollectionsPrintView(CollectionsView):
    template = "billing/print/collections.html"


class DuesView(PagesMixin, View):
    permission_required = "billing.view_bill"
    page_title = _("Who owes us")
    active_menu = "billing_dues"

    def get(self, request):
        rows, ages = reports.dues(request.branch)
        return self.page(
            "billing/dues.html", {"rows": rows, "ages": ages, "total": sum(row.due for row in rows)}
        )


# ------------------------------------------------------------------- commission


class CommissionListView(PagesMixin, View):
    permission_required = "billing.view_commissionentry"
    page_title = _("Doctors' commission")
    active_menu = "billing_commission"

    def get(self, request):
        payouts = CommissionPayout.objects.select_related("doctor__user", "mode", "paid_by")
        return self.page(
            "billing/commission_list.html",
            {"rows": commission.owed_to_doctors(), "payouts": list(payouts[:50])},
        )


class CommissionView(PagesMixin, View):
    """What one doctor has earned, what can be paid now, and paying it."""

    permission_required = "billing.view_commissionentry"
    active_menu = "billing_commission"

    def respond(self, doctor, form, status=200):
        return self.page(
            "billing/commission.html",
            {
                "doctor": doctor,
                "page_title": doctor.display_name,
                **commission.statement(doctor),
                "form": form,
                "can_pay": self.request.user.has_perm("billing.add_commissionpayout"),
            },
            status=status,
        )

    def get(self, request, pk):
        doctor = get_object_or_404(Doctor.objects.select_related("user"), pk=pk)
        return self.respond(doctor, PayoutForm(**self.form_args()))

    def post(self, request, pk):
        if not request.user.has_perm("billing.add_commissionpayout"):
            raise PermissionDenied
        doctor = get_object_or_404(Doctor.objects.select_related("user"), pk=pk)
        form = PayoutForm(request.POST, **self.form_args())
        if form.is_valid():
            try:
                payout = commission.pay(
                    doctor,
                    expected=_amount(request.POST.get("expected")),
                    actor=request.user,
                    **form.cleaned_data,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(
                    request, _("%(n)s: %(amount)s paid.") % {"n": payout.number, "amount": payout.amount}
                )
                return redirect("billing:commissions")
        return self.respond(doctor, form, status=400)


class PayoutPrintView(PagesMixin, TemplateView):
    template_name = "billing/print/payout.html"
    permission_required = "billing.view_commissionpayout"

    def get_context_data(self, **kwargs):
        payout = get_object_or_404(
            CommissionPayout.objects.select_related("doctor__user", "mode", "paid_by"), pk=self.kwargs["pk"]
        )
        return {
            **super().get_context_data(**kwargs),
            "payout": payout,
            "entries": list(payout.entries.select_related("bill__patient", "line")),
            "page_title": payout.number,
        }


# --------------------------------------------------------------------- packages


class PackageListView(PagesMixin, View):
    permission_required = "billing.view_package"
    page_title = _("Packages")
    active_menu = "billing_packages"

    def get(self, request):
        rows = list(Package.objects.select_related("service").prefetch_related("items__service"))
        for row in rows:
            row.price = row.service.price_for(branch=request.branch)
        return self.page("billing/package_list.html", {"rows": rows})


class PackageEditView(PagesMixin, View):
    permission_required = "billing.change_package"
    page_title = _("Package")
    active_menu = "billing_packages"

    def package(self, pk):
        return get_object_or_404(Package, pk=pk) if pk else None

    def lines(self, package, data=None):
        initial = None
        if package is not None and data is None:
            names = ("kind", "service", "max_quantity", "max_amount")
            initial = [{name: getattr(item, name) for name in names} for item in package.items.all()]
        return lines_formset(PackageItemForm, extra=0 if initial else 1)(
            data, initial=initial, prefix="line", form_kwargs=self.form_args()
        )

    def respond(self, form, formset, status=200):
        return self.page(
            "billing/package_form.html",
            {
                "form": form,
                "formset": formset,
                "lines_title": _("What it includes"),
                "add_label": _("Add another"),
                "save_label": _("Save"),
            },
            status,
        )

    def get(self, request, pk=None):
        package = self.package(pk)
        return self.respond(PackageForm(instance=package, **self.form_args()), self.lines(package))

    def post(self, request, pk=None):
        package = self.package(pk)
        form = PackageForm(request.POST, instance=package, **self.form_args())
        formset = self.lines(package, request.POST)
        if form.is_valid() and formset.is_valid():
            rows = [
                {name: value for name, value in line.cleaned_data.items() if name != "DELETE"}
                for line in formset.forms
                if line.cleaned_data.get("kind") or line.cleaned_data.get("service")
                if not line.cleaned_data.get("DELETE")
            ]
            if rows:
                save_package(form, rows)
                messages.success(request, _("Saved."))
                return redirect("billing:packages")
            form.add_error(None, _("Say what is in it."))
        return self.respond(form, formset, status=400)
