"""Customers, dues, offers and quotations (M3); expiry, counts and stock requests (M4)."""

from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import DecimalField, F, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django.views.generic import View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.tenancy import tenant_context
from apps.lab import barcode
from apps.tenants.models import Tenant

from . import customers, shelf
from .forms import (
    CollectForm,
    CountStartForm,
    CustomerForm,
    PromotionForm,
    RequestForm,
    RequestLineForm,
    StoreSettingsForm,
)
from .models import (
    CountStatus,
    Customer,
    CustomerPayment,
    Promotion,
    Quotation,
    RequestStatus,
    Sale,
    SaleReturn,
    StockCount,
    StockLevel,
    TransferRequest,
    money,
)
from .stock import NEAR_EXPIRY_DAYS
from .views import LinesView, RangeMixin, StoreMixin

ZERO = Value(0, output_field=DecimalField(max_digits=12, decimal_places=2))


def _said(exc):
    return " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)


def _sum(queryset, field):
    return Coalesce(Subquery(queryset.values("customer_id").annotate(n=Sum(field)).values("n")[:1]), ZERO)


def with_balance(customers_qs):
    """Customers with what each owes worked out in the database, to sort and filter on."""
    sales = Sale.objects.filter(customer=OuterRef("pk")).order_by()
    paid = CustomerPayment.objects.filter(customer=OuterRef("pk")).order_by()
    back = (
        SaleReturn.objects.filter(sale__customer=OuterRef("pk"))
        .order_by()
        .values("sale__customer")
        .annotate(n=Sum("to_account"))
        .values("n")[:1]
    )
    return customers_qs.annotate(
        owes=F("opening_due") + _sum(sales, "due") - _sum(paid, "amount") - Coalesce(Subquery(back), ZERO)
    )


# ----------------------------------------------------------------- customers


class CustomerListView(StoreMixin, View):
    permission_required = "pharmacy.view_customer"
    page_title = _("Customers")
    active_menu = "pharmacy_customers"

    def get(self, request):
        owing = with_balance(Customer.objects.all()).filter(owes__gt=0)
        return self.page(
            "pharmacy/customers.html",
            {
                "can_add": request.user.has_perm("pharmacy.add_customer"),
                "owed": money(owing.aggregate(n=Sum("owes"))["n"]),
                "owing": owing.count(),
            },
        )


class CustomerTable(ServerSideDataTableView):
    model = Customer
    permission_required = "pharmacy.view_customer"
    export_filename = "customers"
    default_order = ("name",)
    columns = [
        DataTableColumn("name", title="Name"),
        DataTableColumn("phone", title="Phone"),
        DataTableColumn("credit_limit", title="Credit limit", searchable=False),
        DataTableColumn("discount_percent", title="Usual discount %", searchable=False),
        DataTableColumn("owes", title="Owes", searchable=False, render=lambda o, view: str(money(o.owes))),
        DataTableColumn("points", title="Points", searchable=False),
        DataTableColumn(
            "url", title="", orderable=False, searchable=False, render=lambda o, view: o.get_absolute_url()
        ),
    ]

    def get_base_queryset(self):
        return with_balance(Customer.objects.all())

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        if self.request.GET.get("owing"):
            queryset = queryset.filter(owes__gt=0)
        return queryset


class CustomerFormView(StoreMixin, View):
    active_menu = "pharmacy_customers"

    def get_customer(self, pk):
        return get_object_or_404(Customer, pk=pk) if pk else Customer(tenant=self.request.tenant)

    def get(self, request, pk=None):
        customer = self.get_customer(pk)
        initial = {"name": request.GET.get("name", ""), "phone": request.GET.get("phone", "")}
        form = CustomerForm(instance=customer, initial=initial if not pk else None, **self.form_args())
        return self.respond(form, customer)

    def post(self, request, pk=None):
        customer = self.get_customer(pk)
        form = CustomerForm(request.POST, instance=customer, **self.form_args())
        if form.is_valid():
            customer = form.save()
            messages.success(request, _("%(name)s is saved.") % {"name": customer.name})
            return redirect(customer.get_absolute_url())
        return self.respond(form, customer, status=400)

    def respond(self, form, customer, status=200):
        title = customer.name if customer.pk else self.page_title
        return self.page("pharmacy/customer_form.html", {"form": form, "page_title": title}, status=status)


class CustomerAddView(CustomerFormView):
    permission_required = "pharmacy.add_customer"
    page_title = _("New customer")


class CustomerEditView(CustomerFormView):
    permission_required = "pharmacy.change_customer"
    page_title = _("Edit customer")


class CustomerDetailView(StoreMixin, View):
    permission_required = "pharmacy.view_customer"
    active_menu = "pharmacy_customers"

    def get(self, request, pk, form=None, status=200):
        customer = get_object_or_404(Customer.objects.select_related("patient"), pk=pk)
        can_collect = request.user.has_perm("pharmacy.add_customerpayment")
        return self.page(
            "pharmacy/customer_detail.html",
            {
                "customer": customer,
                "page_title": customer.name,
                "balance": customer.balance,
                "ledger": customers.ledger(customer),
                "sales": customer.sales.select_related("store")[:15],
                "form": form or (CollectForm(**self.form_args()) if can_collect else None),
                "can_edit": request.user.has_perm("pharmacy.change_customer"),
                "last_payment": (
                    customer.payments.filter(pk=request.GET.get("paid") or 0).first()
                    if (request.GET.get("paid") or "").isdigit()
                    else None
                ),
            },
            status=status,
        )

    def post(self, request, pk):
        if not request.user.has_perm("pharmacy.add_customerpayment"):
            raise PermissionDenied
        customer = get_object_or_404(Customer, pk=pk)
        form = CollectForm(request.POST, **self.form_args())
        if form.is_valid():
            try:
                payment = customers.collect(
                    customer, store=self.store, actor=request.user, **form.cleaned_data
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(
                    request,
                    _("%(amount)s received, %(number)s.")
                    % {"amount": payment.amount, "number": payment.number},
                )
                return redirect(f"{customer.get_absolute_url()}?paid={payment.pk}")
        return self.get(request, pk, form=form, status=400)


class CustomerStatementView(StoreMixin, View):
    """The account on paper, to hand over or send."""

    permission_required = "pharmacy.view_customer"

    def get(self, request, pk):
        customer = get_object_or_404(Customer, pk=pk)
        return render(
            request,
            "pharmacy/print/statement.html",
            {
                "customer": customer,
                "ledger": customers.ledger(customer),
                "balance": customer.balance,
                "now": timezone.now(),
            },
        )


class DuePaymentPrintView(StoreMixin, View):
    permission_required = "pharmacy.view_customerpayment"

    def get(self, request, pk):
        payment = get_object_or_404(
            CustomerPayment.objects.select_related("customer", "mode", "received_by"), pk=pk
        )
        return render(
            request,
            "pharmacy/print/due_receipt.html",
            {"payment": payment, "balance": payment.customer.balance, "store": payment.store},
        )


# ----------------------------------------------------------------- promotions


class PromotionListView(StoreMixin, View):
    permission_required = "pharmacy.view_promotion"
    page_title = _("Promotions")
    active_menu = "pharmacy_promotions"

    def get(self, request):
        today = timezone.localdate()
        rows = list(Promotion.objects.select_related("category").prefetch_related("medicines")[:200])
        for row in rows:
            row.running = (
                row.is_active and row.starts_on <= today and (row.ends_on is None or row.ends_on >= today)
            )
        return self.page(
            "pharmacy/promotions.html",
            {"promotions": rows, "can_add": request.user.has_perm("pharmacy.add_promotion")},
        )


class PromotionFormView(StoreMixin, View):
    active_menu = "pharmacy_promotions"

    def get_promotion(self, pk):
        return get_object_or_404(Promotion, pk=pk) if pk else Promotion(tenant=self.request.tenant)

    def get(self, request, pk=None):
        promotion = self.get_promotion(pk)
        return self.respond(PromotionForm(instance=promotion, **self.form_args()), promotion)

    def post(self, request, pk=None):
        promotion = self.get_promotion(pk)
        form = PromotionForm(request.POST, instance=promotion, **self.form_args())
        if form.is_valid():
            promotion = form.save()
            messages.success(request, _("%(name)s is saved.") % {"name": promotion.name})
            return redirect("pharmacy:promotions")
        return self.respond(form, promotion, status=400)

    def respond(self, form, promotion, status=200):
        title = promotion.name if promotion.pk else self.page_title
        return self.page("pharmacy/promotion_form.html", {"form": form, "page_title": title}, status=status)


class PromotionAddView(PromotionFormView):
    permission_required = "pharmacy.add_promotion"
    page_title = _("New promotion")


class PromotionEditView(PromotionFormView):
    permission_required = "pharmacy.change_promotion"
    page_title = _("Edit promotion")


# ----------------------------------------------------------------- quotations


class QuotationListView(StoreMixin, View):
    permission_required = "pharmacy.view_quotation"
    page_title = _("Quotations")
    active_menu = "pharmacy_quotations"

    def get(self, request):
        rows = Quotation.objects.filter(store=self.store).select_related("customer", "sale", "made_by")[:200]
        return self.page("pharmacy/quotations.html", {"quotations": rows})


class QuotationPrintView(StoreMixin, View):
    """The quotation to hand over, with a barcode the till scans to ring it up."""

    permission_required = "pharmacy.view_quotation"

    def get(self, request, pk):
        quotation = get_object_or_404(Quotation.objects.select_related("customer", "store", "made_by"), pk=pk)
        return render(
            request,
            "pharmacy/print/quotation.html",
            {
                "quotation": quotation,
                "sums": customers.quotation_sums(quotation),
                "bars": barcode.bars(quotation.number),
            },
        )


# ----------------------------------------------------------- the till's settings


class StoreSettingsView(StoreMixin, View):
    permission_required = "pharmacy.change_store"
    page_title = _("Till settings")
    active_menu = "pharmacy_settings"

    def get(self, request, form=None, status=200):
        form = form or StoreSettingsForm(instance=self.store, **self.form_args())
        return self.page("pharmacy/store_settings.html", {"form": form}, status=status)

    def post(self, request):
        form = StoreSettingsForm(request.POST, instance=self.store, **self.form_args())
        if form.is_valid():
            form.save()
            messages.success(request, _("%(store)s's till settings are saved.") % {"store": self.store})
            return redirect("pharmacy:settings")
        return self.get(request, form=form, status=400)


# ------------------------------------------------------- the bill, by its link


def public_receipt(request, token):
    """The bill the customer was texted a link to. Nobody signs in; the link is the key."""
    found = customers.read_receipt_token(token)
    if found is None:
        raise Http404
    tenant = Tenant.objects.filter(pk=found[0]).first()
    if tenant is None:
        raise Http404
    request.tenant = tenant
    with tenant_context(tenant):
        sale = Sale.objects.filter(pk=found[1]).select_related("store", "patient", "sold_by").first()
        if sale is None:
            raise Http404
        return render(
            request,
            "pharmacy/print/slip.html",
            {
                "sale": sale,
                "lines": list(sale.lines.select_related("medicine")),
                "payments": list(sale.payments.select_related("mode")),
                "width": "80",
                "public": True,
            },
        )


# ---------------------------------------------------------------------- expiry


class ExpiryView(StoreMixin, View):
    """Expired and nearly expired stock: written off, or sent back to who supplied it."""

    permission_required = "pharmacy.view_stocklevel"
    page_title = _("Expiry")
    active_menu = "pharmacy_expiry"

    def get(self, request, status=200):
        typed = request.GET.get("days") or ""
        days = min(int(typed), 730) if typed.isdigit() else NEAR_EXPIRY_DAYS
        today = timezone.localdate()
        levels = (
            StockLevel.objects.in_stock()
            .filter(store=self.store, batch__expires_on__lte=today + timedelta(days=days))
            .select_related("batch__medicine", "batch__supplier")
            .first_to_expire()
        )
        expired = [level for level in levels if level.batch.expires_on < today]
        soon = [level for level in levels if level.batch.expires_on >= today]
        for level in [*expired, *soon]:
            level.value = money(level.quantity * level.batch.unit_cost)
        return self.page(
            "pharmacy/expiry.html",
            {
                "days": days,
                "expired": expired,
                "soon": soon,
                "expired_value": money(sum(level.value for level in expired)),
                "soon_value": money(sum(level.value for level in soon)),
                "can_act": request.user.has_perm("pharmacy.adjust_stocklevel"),
            },
            status=status,
        )

    def post(self, request):
        if not request.user.has_perm("pharmacy.adjust_stocklevel"):
            raise PermissionDenied
        picked = [int(pk) for pk in request.POST.getlist("level") if pk.isdigit()]
        try:
            if request.POST.get("action") == "return":
                notes = shelf.send_back(
                    self.store, picked, reason=request.POST.get("reason", ""), actor=request.user
                )
                messages.success(
                    request,
                    ngettext(
                        "%(n)d batch is going back: %(numbers)s.",
                        "%(n)d batches are going back: %(numbers)s.",
                        len(notes),
                    )
                    % {"n": len(notes), "numbers": ", ".join(note.number for note in notes)},
                )
            else:
                count, value = shelf.clear_expired(self.store, picked, actor=request.user)
                messages.success(
                    request,
                    ngettext(
                        "%(n)d batch written off, %(value)s at cost.",
                        "%(n)d batches written off, %(value)s at cost.",
                        count,
                    )
                    % {"n": count, "value": value},
                )
        except ValidationError as exc:
            messages.error(request, _said(exc))
            return self.get(request, status=400)
        return redirect("pharmacy:expiry")


class WrittenOffView(RangeMixin, StoreMixin, View):
    permission_required = "pharmacy.view_stockmove"
    page_title = _("Written off")
    active_menu = "pharmacy_written_off"

    def get(self, request):
        start, end = self.range()
        return self.page(
            "pharmacy/written_off.html",
            {"start": start, "end": end, "report": shelf.written_off(self.store, start, end)},
        )


# ---------------------------------------------------------------------- counts


def sheet_order(count):
    """The sheet as it is walked: each medicine together, its batches first to expire first."""
    lines = count.lines.select_related("batch__medicine")
    return sorted(lines, key=lambda line: (line.batch.medicine.label.lower(), line.batch.expires_on))


class CountListView(StoreMixin, View):
    permission_required = "pharmacy.view_stockcount"
    page_title = _("Stock counts")
    active_menu = "pharmacy_counts"

    def get(self, request, form=None, status=200):
        can_add = request.user.has_perm("pharmacy.add_stockcount")
        return self.page(
            "pharmacy/counts.html",
            {
                "counts": StockCount.objects.filter(store=self.store).select_related(
                    "started_by", "posted_by"
                )[:100],
                "form": form or (CountStartForm(**self.form_args()) if can_add else None),
            },
            status=status,
        )

    def post(self, request):
        if not request.user.has_perm("pharmacy.add_stockcount"):
            raise PermissionDenied
        form = CountStartForm(request.POST, **self.form_args())
        if form.is_valid():
            try:
                count = shelf.start_count(self.store, actor=request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                return redirect(count.get_absolute_url())
        return self.get(request, form=form, status=400)


class CountDetailView(StoreMixin, View):
    """The count sheet: type what is on the shelf, keep it, and post it when done."""

    permission_required = "pharmacy.view_stockcount"
    active_menu = "pharmacy_counts"

    def get(self, request, pk, status=200):
        count = get_object_or_404(
            StockCount.objects.select_related("store", "started_by", "posted_by"), pk=pk
        )
        lines = sheet_order(count)
        counted = [line for line in lines if line.counted is not None]
        return self.page(
            "pharmacy/count_detail.html",
            {
                "count": count,
                "page_title": count.number,
                "lines": lines,
                "counted": len(counted),
                "found": money(sum(line.value for line in counted if line.value > 0)),
                "missing": money(-sum(line.value for line in counted if line.value < 0)),
                "open": count.status == CountStatus.COUNTING,
                "can_count": request.user.has_perm("pharmacy.add_stockcount"),
                "can_post": request.user.has_perm("pharmacy.change_stockcount"),
            },
            status=status,
        )

    def post(self, request, pk):
        count = get_object_or_404(StockCount, pk=pk)
        action = request.POST.get("action", "keep")
        needed = "pharmacy.add_stockcount" if action == "keep" else "pharmacy.change_stockcount"
        if not request.user.has_perm(needed):
            raise PermissionDenied
        typed = {}
        for key, value in request.POST.items():
            if key.startswith("line-") and key[5:].isdigit():
                value = value.strip()
                typed[int(key[5:])] = int(value) if value.lstrip("-").isdigit() else None
        try:
            if action == "cancel":
                shelf.cancel_count(count)
                messages.success(
                    request, _("%(number)s is cancelled. Nothing moved.") % {"number": count.number}
                )
            else:
                kept = shelf.keep_counts(count, typed)
                if action == "post":
                    count = shelf.post_count(count, actor=request.user)
                    messages.success(
                        request,
                        _("%(number)s is posted: %(found)s found and %(missing)s missing, at cost.")
                        % {
                            "number": count.number,
                            "found": count.found_value,
                            "missing": count.missing_value,
                        },
                    )
                else:
                    messages.success(
                        request, ngettext("%(n)d line kept.", "%(n)d lines kept.", kept) % {"n": kept}
                    )
        except ValidationError as exc:
            messages.error(request, _said(exc))
            return self.get(request, pk, status=400)
        return redirect(count.get_absolute_url())


class CountSheetView(StoreMixin, View):
    """A blank sheet to count on paper."""

    permission_required = "pharmacy.view_stockcount"

    def get(self, request, pk):
        count = get_object_or_404(StockCount.objects.select_related("store"), pk=pk)
        return render(
            request,
            "pharmacy/print/count_sheet.html",
            {"count": count, "lines": sheet_order(count)},
        )


# -------------------------------------------------------------------- requests


class RequestListView(StoreMixin, View):
    permission_required = "pharmacy.view_transferrequest"
    page_title = _("Stock requests")
    active_menu = "pharmacy_requests"

    def get(self, request):
        rows = TransferRequest.objects.select_related("wanted_at", "asked_of", "asked_by").prefetch_related(
            "lines"
        )
        return self.page(
            "pharmacy/requests.html",
            {
                "received": rows.filter(asked_of=self.store)[:100],
                "made": rows.filter(wanted_at=self.store)[:100],
                "can_add": request.user.has_perm("pharmacy.add_transferrequest") and len(self.stores) > 1,
                "one_store": len(self.stores) < 2,
            },
        )


class RequestAddView(LinesView):
    permission_required = "pharmacy.add_transferrequest"
    page_title = _("Ask another store for stock")
    active_menu = "pharmacy_requests"
    form_class, line_class = RequestForm, RequestLineForm
    save_label = _("Ask for it")

    def head(self, data=None, **kwargs):
        return super().head(data, wanted_at=self.store, **kwargs)

    def get(self, request):
        return self.respond(self.head(), self.lines())

    def post(self, request):
        return self.handle(request)

    def save(self, request, data, rows):
        asked = shelf.ask(
            wanted_at=self.store,
            asked_of=data["asked_of"],
            lines=[(row["medicine"], row["units"]) for row in rows],
            note=data["note"],
            actor=request.user,
        )
        messages.success(
            request, _("%(number)s is with %(store)s.") % {"number": asked.number, "store": asked.asked_of}
        )
        return redirect(asked.get_absolute_url())


class RequestDetailView(StoreMixin, View):
    permission_required = "pharmacy.view_transferrequest"
    active_menu = "pharmacy_requests"

    def get(self, request, pk, status=200):
        asked = get_object_or_404(
            TransferRequest.objects.select_related(
                "wanted_at", "asked_of", "asked_by", "answered_by", "transfer"
            ),
            pk=pk,
        )
        lines = list(asked.lines.select_related("medicine"))
        for line in lines:
            line.on_hand = (
                StockLevel.objects.usable()
                .filter(store=asked.asked_of, batch__medicine=line.medicine)
                .units()
            )
        is_open = asked.status == RequestStatus.OPEN
        may = request.user.has_perm("pharmacy.change_transferrequest")
        return self.page(
            "pharmacy/request_detail.html",
            {
                "asked": asked,
                "page_title": asked.number,
                "lines": lines,
                "can_answer": is_open and may and asked.asked_of_id == self.store.pk,
                "can_withdraw": is_open and may and asked.wanted_at_id == self.store.pk,
            },
            status=status,
        )

    def post(self, request, pk):
        if not request.user.has_perm("pharmacy.change_transferrequest"):
            raise PermissionDenied
        asked = get_object_or_404(TransferRequest, pk=pk)
        action = request.POST.get("action")
        try:
            if action == "withdraw" and asked.wanted_at_id == self.store.pk:
                shelf.withdraw(asked, actor=request.user)
                messages.success(request, _("%(number)s is withdrawn.") % {"number": asked.number})
            elif action == "refuse" and asked.asked_of_id == self.store.pk:
                shelf.refuse(asked, answer_note=request.POST.get("answer", ""), actor=request.user)
                messages.success(request, _("%(number)s is refused.") % {"number": asked.number})
            elif action == "send" and asked.asked_of_id == self.store.pk:
                sending = {
                    int(key[5:]): int(value or 0)
                    for key, value in request.POST.items()
                    if key.startswith("send-") and key[5:].isdigit() and (value or "0").isdigit()
                }
                asked = shelf.answer(asked, sending, actor=request.user)
                messages.success(
                    request,
                    _("%(transfer)s is on its way to %(store)s.")
                    % {"transfer": asked.transfer.number, "store": asked.wanted_at},
                )
            else:
                raise PermissionDenied
        except ValidationError as exc:
            messages.error(request, _said(exc))
            return self.get(request, pk, status=400)
        return redirect(asked.get_absolute_url())
