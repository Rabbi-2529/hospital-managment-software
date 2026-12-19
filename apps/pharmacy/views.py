"""The pharmacy screens.

Nearly everything here happens in one store at a time. `StoreMixin` works out which: the
one just chosen, else the one used last, else the first in this branch.
"""

from datetime import date, timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import F, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardPermissionMixin
from apps.emr.models import Prescription, PrescriptionItem
from apps.ipd.services import current_admission
from apps.masters.models import Medicine, PaymentKind, PaymentMode
from apps.patients.models import Patient
from apps.subscriptions.features import PRESCRIBING

from . import buying, reports, selling, shelf, stock
from .forms import (
    BatchActionForm,
    CounterForm,
    InvoiceForm,
    OpeningStockForm,
    OrderForm,
    OrderLineForm,
    PaymentForm,
    ReceiptForm,
    ReceiptLineForm,
    ShelfRuleForm,
    TransferForm,
    TransferLineForm,
    line_data,
    lines_formset,
)
from .models import (
    NEAR_EXPIRY_DAYS,
    GoodsReceipt,
    OrderStatus,
    PurchaseOrder,
    Sale,
    ShelfRule,
    StockLevel,
    StockMove,
    StockTransfer,
    Store,
    SupplierInvoice,
    SupplierReturn,
)


def _say(request, exc):
    for message in exc.messages:
        messages.error(request, message)


def _day(text, default=None):
    try:
        return date.fromisoformat(text or "")
    except ValueError:
        return default or timezone.localdate()


class StoreMixin(DashboardPermissionMixin):
    """A pharmacy screen, knowing which store it is about."""

    session_key = "pharmacy_store"
    home_label, home_url = _("Pharmacy"), "pharmacy:home"
    home_permission = "pharmacy.view_stocklevel"
    no_store_template = "pharmacy/no_store.html"

    @cached_property
    def stores(self):
        rows = Store.objects.active().select_related("branch")
        if self.request.branch is not None:
            rows = rows.filter(branch=self.request.branch)
        return list(rows)

    @cached_property
    def store(self):
        wanted = self.request.GET.get("store") or self.request.POST.get("store")
        wanted = wanted or self.request.session.get(self.session_key)
        chosen = next((s for s in self.stores if str(s.pk) == str(wanted)), None)
        chosen = chosen or next(iter(self.stores), None)
        if chosen is not None and self.request.session.get(self.session_key) != chosen.pk:
            self.request.session[self.session_key] = chosen.pk
        return chosen

    def dispatch(self, request, *args, **kwargs):
        allowed = request.user.is_authenticated and getattr(request, "tenant", None) is not None
        if allowed and self.has_permission() and self.store is None:
            return self.page(self.no_store_template, {"page_title": _("No store yet")})
        return super().dispatch(request, *args, **kwargs)

    def page(self, template, context, status=200):
        # Somebody may open one screen of the store and not its front page.
        opens_home = self.request.user.has_perm(self.home_permission)
        crumbs = [{"label": self.home_label, "url": reverse(self.home_url) if opens_home else ""}]
        context = {
            "store": self.store,
            "stores": self.stores,
            "active_menu": self.active_menu,
            "page_title": self.page_title,
            "breadcrumbs": [*crumbs, {"label": context.get("page_title") or self.page_title}],
            **context,
        }
        return render(self.request, template, context, status=status)

    def form_args(self):
        return {"tenant": self.request.tenant}


# ------------------------------------------------------------------------ home


class HomeView(StoreMixin, View):
    permission_required = "pharmacy.view_stocklevel"
    page_title = _("Pharmacy")
    active_menu = "pharmacy"

    def get(self, request):
        today = timezone.localdate()
        ending = list(stock.expiring(self.store))
        book = None
        if request.user.has_perm("pharmacy.report_sale"):
            book = reports.day_book(self.store, today)
        return self.page(
            "pharmacy/home.html",
            {
                "breadcrumbs": [],
                "low": stock.low_stock(self.store)[:12],
                "expired": [level for level in ending if level.batch.is_expired],
                "ending": [level for level in ending if not level.batch.is_expired][:12],
                "near_days": NEAR_EXPIRY_DAYS,
                "waiting": list(selling.waiting_prescriptions()[:12]),
                "arriving": list(self.store.transfers_in.filter(status="sent").select_related("from_store")),
                "book": book,
            },
        )


# --------------------------------------------------------------------- counter


class LookupView(StoreMixin, View):
    """Medicines for the till, with the batches they would be sold from."""

    permission_required = "pharmacy.add_sale"

    def get(self, request):
        key = request.GET.get("pk") or ""
        if key.isdigit():
            medicine = get_object_or_404(Medicine.objects.active(), pk=key)
            return JsonResponse({"results": [selling.till_row(medicine, self.store)], "exact": True})
        term = (request.GET.get("q") or "").strip()
        if len(term) < 2:
            return JsonResponse({"results": []})
        medicines = Medicine.objects.active()
        exact = medicines.filter(Q(barcode=term) | Q(code__iexact=term)).first()
        if exact is not None:
            return JsonResponse({"results": [selling.till_row(exact, self.store)], "exact": True})
        found = medicines.filter(Q(brand_name__icontains=term) | Q(generic_name__icontains=term))[:15]
        return JsonResponse({"results": [selling.till_row(m, self.store) for m in found], "exact": False})


class CounterView(StoreMixin, View):
    """The till. One page for a passer-by, a prescription, and a patient in a bed."""

    permission_required = "pharmacy.add_sale"
    page_title = _("Counter")
    active_menu = "pharmacy_counter"

    def _prescription(self, data):
        key = data.get("prescription") or ""
        if not key.isdigit():
            return None
        return Prescription.objects.select_related("patient", "doctor__user").filter(pk=key).first()

    def respond(self, form, cart, prescription, status=200):
        return self.page(
            "pharmacy/counter.html",
            {
                "form": form,
                "cart": cart,
                "prescription": prescription,
                "rx_lines": selling.prescription_lines(prescription, self.store) if prescription else [],
                "allergies": list(prescription.patient.allergies.all()) if prescription else [],
            },
            status=status,
        )

    def get(self, request):
        prescription = self._prescription(request.GET)
        cash = PaymentMode.objects.active().filter(kind=PaymentKind.CASH).first()
        initial, cart = {"mode": cash}, []
        patient = request.GET.get("patient") or ""
        if patient.isdigit() and (patient := Patient.objects.filter(pk=patient).first()):
            initial |= {"patient": patient.pk, "on_bill": current_admission(patient) is not None}
        if prescription is not None:
            initial |= {
                "patient": prescription.patient_id,
                "prescribed_by": prescription.doctor.display_name,
                "on_bill": current_admission(prescription.patient) is not None,
            }
            for row in selling.prescription_lines(prescription, self.store):
                # Nothing with a recorded allergy goes in the basket by itself.
                if row["medicine"] and row["available"] and not row["allergies"]:
                    units = min(row["left"] or (0 if row["given"] else 1), row["available"])
                    if units:
                        till = selling.till_row(row["medicine"], self.store)
                        cart.append({**till, "quantity": units, "item": row["item"].pk})
        return self.respond(CounterForm(initial=initial, **self.form_args()), cart, prescription)

    def _cart(self, request, prescription):
        """The basket as posted. Three lists side by side, one entry for each row."""
        rows = zip(
            request.POST.getlist("medicine"),
            request.POST.getlist("quantity"),
            request.POST.getlist("item"),
            strict=False,
        )
        rows = [(m, q, i) for m, q, i in rows if m.isdigit()]
        medicines = Medicine.objects.active().in_bulk([int(m) for m, _q, _i in rows])
        items = {}
        if prescription is not None:
            items = {str(i.pk): i for i in PrescriptionItem.objects.filter(prescription=prescription)}
        return [
            {
                "medicine": medicines[int(m)],
                "quantity": int(q) if q.isdigit() else 0,
                "prescription_item": items.get(i),
            }
            for m, q, i in rows
            if int(m) in medicines
        ]

    def post(self, request):
        prescription = self._prescription(request.POST)
        form = CounterForm(request.POST, **self.form_args())
        lines = self._cart(request, prescription)
        if form.is_valid():
            data = {"patient": None, "on_bill": False, **form.cleaned_data}
            try:
                admission = self._admission(data.pop("on_bill"), data["patient"])
                sale = selling.sell(
                    self.store,
                    lines,
                    prescription=prescription,
                    admission=admission,
                    actor=request.user,
                    **data,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("%(number)s saved.") % {"number": sale.number})
                return redirect("pharmacy:sale", pk=sale.pk)
        cart = [
            {
                **selling.till_row(line["medicine"], self.store),
                "quantity": line["quantity"],
                "item": line["prescription_item"].pk if line["prescription_item"] else "",
            }
            for line in lines
        ]
        return self.respond(form, cart, prescription, status=400)

    @staticmethod
    def _admission(on_bill, patient):
        if not on_bill:
            return None
        if patient is None:
            raise stock.PharmacyError(_("Choose the patient whose bill it goes on."))
        admission = current_admission(patient)
        if admission is None:
            raise stock.PharmacyError(_("%(name)s is not in a bed.") % {"name": patient.full_name})
        return admission


class PrescriptionQueueView(StoreMixin, View):
    permission_required = "emr.view_prescription"
    modules = PRESCRIBING
    page_title = _("Prescriptions to dispense")
    active_menu = "pharmacy_queue"

    def get(self, request):
        return self.page(
            "pharmacy/queue.html",
            {
                "waiting": list(selling.waiting_prescriptions()[:200]),
                "days": selling.PRESCRIPTION_DAYS,
                "can_sell": request.user.has_perm("pharmacy.add_sale"),
            },
        )


class PrescriptionCloseView(DashboardPermissionMixin, View):
    permission_required = "pharmacy.add_sale"
    modules = PRESCRIBING

    def post(self, request, pk):
        prescription = get_object_or_404(Prescription, pk=pk, is_dispensed=False)
        selling.close_prescription(prescription)
        messages.success(request, _("%(number)s closed.") % {"number": prescription.number})
        return redirect("pharmacy:queue")


# ----------------------------------------------------------------------- sales


class SaleTable(ServerSideDataTableView):
    model = Sale
    permission_required = "pharmacy.view_sale"
    export_filename = "pharmacy-sales"
    default_order = ("-sold_at",)
    columns = [
        DataTableColumn("number", title="No."),
        DataTableColumn("sold_at", title="When"),
        DataTableColumn("patient", field="patient__full_name", title="Patient"),
        DataTableColumn("customer_name", title="Customer"),
        DataTableColumn("store", field="store__name", title="Store"),
        DataTableColumn("total", title="Total", searchable=False),
        DataTableColumn(
            "paid",
            title="Paid",
            orderable=False,
            searchable=False,
            render=lambda o, v: _("Inpatient bill") if o.admission_id else str(o.mode or "--"),
        ),
        DataTableColumn(
            "actions",
            searchable=False,
            orderable=False,
            title="",
            render=lambda o, v: reverse("pharmacy:sale", kwargs={"pk": o.pk}),
        ),
    ]

    def get_base_queryset(self):
        return Sale.objects.select_related("patient", "store", "mode")


class SaleListView(StoreMixin, View):
    permission_required = "pharmacy.view_sale"
    page_title = _("Sales")
    active_menu = "pharmacy_sales"

    def get(self, request):
        return self.page("pharmacy/sale_list.html", {})


def _sale(pk):
    return get_object_or_404(
        Sale.objects.select_related(
            "patient", "store__branch", "mode", "sold_by", "admission", "prescription", "discount_reason"
        ).prefetch_related("lines__medicine", "lines__batch", "lines__returns", "returns__lines__line"),
        pk=pk,
    )


class SaleDetailView(DashboardPermissionMixin, View):
    permission_required = "pharmacy.view_sale"

    def respond(self, request, sale, status=200, **extra):
        from apps.masters.models import PaymentMode

        return render(
            request,
            "pharmacy/sale_detail.html",
            {
                "sale": sale,
                "modes": list(PaymentMode.objects.active()),
                "can_return": request.user.has_perm("pharmacy.add_salereturn")
                and any(line.returnable for line in sale.lines.all()),
                "page_title": sale.number,
                "active_menu": "pharmacy_sales",
                "breadcrumbs": [
                    {"label": _("Sales"), "url": reverse("pharmacy:sales")},
                    {"label": sale.number},
                ],
                **extra,
            },
            status=status,
        )

    def get(self, request, pk):
        return self.respond(request, _sale(pk))


class SaleReturnView(SaleDetailView):
    permission_required = "pharmacy.add_salereturn"

    def get(self, request, pk):
        return redirect("pharmacy:sale", pk=pk)

    def post(self, request, pk):
        from apps.masters.models import PaymentMode

        sale = _sale(pk)
        lines = []
        for line in sale.lines.all():
            typed = (request.POST.get(f"back_{line.pk}") or "").strip()
            lines.append((line, int(typed) if typed.isdigit() else 0, f"shelf_{line.pk}" in request.POST))
        mode = request.POST.get("mode") or ""
        mode = PaymentMode.objects.active().filter(pk=mode).first() if mode.isdigit() else None
        try:
            back = selling.take_back(
                sale, lines, reason=request.POST.get("reason", ""), mode=mode, actor=request.user
            )
        except ValidationError as exc:
            _say(request, exc)
        else:
            messages.success(
                request,
                _("%(number)s saved. Refund %(amount)s.") % {"number": back.number, "amount": back.refund},
            )
        return redirect("pharmacy:sale", pk=pk)


class SalePrintView(DashboardPermissionMixin, TemplateView):
    """A4, or a slip for a 58 or 80 mm till printer (?size=58)."""

    permission_required = "pharmacy.view_sale"

    def get_template_names(self):
        if self.request.GET.get("size") in ("58", "80"):
            return ["pharmacy/print/slip.html"]
        return ["pharmacy/print/receipt.html"]

    def get_context_data(self, **kwargs):
        sale = _sale(self.kwargs["pk"])
        return {
            **super().get_context_data(**kwargs),
            "sale": sale,
            "payments": list(sale.payments.select_related("mode")),
            "width": self.request.GET.get("size", "a4"),
            "page_title": sale.number,
        }


# ----------------------------------------------------------------------- stock


class StockTable(StoreMixin, ServerSideDataTableView):
    model = Medicine
    permission_required = "pharmacy.view_stocklevel"
    export_filename = "stock"
    default_order = ("brand_name",)
    columns = [
        DataTableColumn("brand_name", title="Medicine", render=lambda o, v: o.label),
        DataTableColumn("generic_name", title="Generic"),
        DataTableColumn("barcode", title="Barcode"),
        DataTableColumn("rack", title="Rack", searchable=False),
        DataTableColumn("units", title="Units", searchable=False),
        DataTableColumn("reorder", title="Reorder at", searchable=False),
        DataTableColumn(
            "state",
            title="",
            orderable=False,
            searchable=False,
            render=lambda o, v: v.state(o),
        ),
        DataTableColumn(
            "actions",
            searchable=False,
            orderable=False,
            title="",
            render=lambda o, v: reverse("pharmacy:card", kwargs={"pk": o.pk}),
        ),
    ]

    @staticmethod
    def state(row):
        if not row.units:
            return {"label": _("None left"), "css": "badge-danger"}
        if row.reorder and row.units <= row.reorder:
            return {"label": _("Low"), "css": "badge-warning"}
        return {"label": _("In stock"), "css": "badge-success"}

    def get_base_queryset(self):
        held = (
            StockLevel.objects.usable()
            .filter(store=self.store, batch__medicine=OuterRef("pk"))
            .order_by()
            .values("batch__medicine")
            .annotate(n=Sum("quantity"))
            .values("n")
        )
        rule = ShelfRule.objects.filter(store=self.store, medicine=OuterRef("pk"))
        rows = Medicine.objects.active().annotate(
            units=Coalesce(Subquery(held), 0),
            reorder=Coalesce(Subquery(rule.values("reorder_level")[:1]), 0),
            rack=Subquery(rule.values("rack")[:1]),
        )
        wanted = self.request.GET.get("show")
        if wanted == "held":
            return rows.filter(units__gt=0)
        if wanted == "low":
            return rows.filter(reorder__gt=0, units__lte=F("reorder"))
        return rows


class StockListView(StoreMixin, View):
    permission_required = "pharmacy.view_stocklevel"
    page_title = _("Stock")
    active_menu = "pharmacy_stock"

    def get(self, request):
        return self.page(
            "pharmacy/stock_list.html",
            {
                "worth": (
                    stock.value_at_cost(self.store) if request.user.has_perm("pharmacy.report_sale") else None
                ),
                "can_adjust": request.user.has_perm("pharmacy.adjust_stocklevel"),
            },
        )


class StockCardView(StoreMixin, View):
    """One medicine in one store: its batches, its ledger, and what can be done about them."""

    permission_required = "pharmacy.view_stocklevel"
    active_menu = "pharmacy_stock"

    def respond(self, medicine, status=200, **bound):
        user = self.request.user
        rule = ShelfRule.objects.filter(store=self.store, medicine=medicine).first()
        elsewhere = (
            StockLevel.objects.usable()
            .filter(batch__medicine=medicine)
            .exclude(store=self.store)
            .values("store__name")
            .annotate(units=Sum("quantity"))
        )
        context = {
            "medicine": medicine,
            "page_title": medicine.label,
            "units": stock.on_hand(self.store, medicine),
            "levels": list(
                StockLevel.objects.in_stock()
                .filter(store=self.store, batch__medicine=medicine)
                .select_related("batch__supplier")
                .first_to_expire()
            ),
            "elsewhere": list(elsewhere),
            "moves": list(
                StockMove.objects.filter(store=self.store, batch__medicine=medicine).select_related(
                    "batch", "moved_by"
                )[:100]
            ),
            "rule_form": ShelfRuleForm(instance=rule, **self.form_args()),
            "action_form": BatchActionForm(store=self.store, medicine=medicine, **self.form_args()),
            "can_adjust": user.has_perm("pharmacy.adjust_stocklevel"),
            "can_rule": user.has_perm("pharmacy.change_shelfrule"),
            "can_see_cost": user.has_perm("pharmacy.report_sale"),
            **bound,
        }
        return self.page("pharmacy/stock_card.html", context, status=status)

    def get(self, request, pk):
        return self.respond(get_object_or_404(Medicine, pk=pk))

    def post(self, request, pk):
        medicine = get_object_or_404(Medicine, pk=pk)
        if "rule" in request.POST:
            return self._save_rule(request, medicine)
        return self._act(request, medicine)

    def _save_rule(self, request, medicine):
        if not request.user.has_perm("pharmacy.change_shelfrule"):
            raise PermissionDenied
        rule = ShelfRule.objects.filter(store=self.store, medicine=medicine).first()
        rule = rule or ShelfRule(tenant=request.tenant, store=self.store, medicine=medicine)
        form = ShelfRuleForm(request.POST, instance=rule, **self.form_args())
        if not form.is_valid():
            return self.respond(medicine, status=400, rule_form=form)
        form.save()
        messages.success(request, _("Saved."))
        return redirect("pharmacy:card", pk=medicine.pk)

    def _act(self, request, medicine):
        if not request.user.has_perm("pharmacy.adjust_stocklevel"):
            raise PermissionDenied
        form = BatchActionForm(request.POST, store=self.store, medicine=medicine, **self.form_args())
        if form.is_valid():
            data = form.cleaned_data
            batch, units, who = data["batch"], data["quantity"], {"actor": request.user}
            try:
                if data["action"] == "count":
                    stock.recount(self.store, batch, counted=units, note=data["note"], **who)
                elif data["action"] == "return":
                    buying.return_to_supplier(
                        self.store,
                        batch,
                        quantity=units,
                        reason=data["note"],
                        credit=data["credit"] or 0,
                        invoice=data["invoice"],
                        **who,
                    )
                else:
                    stock.write_off(
                        self.store, batch, quantity=units, kind=data["action"], note=data["note"], **who
                    )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("The shelf and the ledger are updated."))
                return redirect("pharmacy:card", pk=medicine.pk)
        return self.respond(medicine, status=400, action_form=form)


class OpeningStockView(StoreMixin, View):
    permission_required = "pharmacy.adjust_stocklevel"
    page_title = _("Opening stock")
    active_menu = "pharmacy_stock"

    def get(self, request):
        initial = {"medicine": request.GET.get("medicine")}
        return self.page(
            "pharmacy/opening.html", {"form": OpeningStockForm(initial=initial, **self.form_args())}
        )

    def post(self, request):
        form = OpeningStockForm(request.POST, **self.form_args())
        if form.is_valid():
            try:
                batch = stock.add_opening_stock(self.store, actor=request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("%(batch)s is on the shelf.") % {"batch": batch})
                return redirect("pharmacy:opening")
        return self.page("pharmacy/opening.html", {"form": form}, status=400)


class AlertsView(StoreMixin, View):
    permission_required = "pharmacy.view_stocklevel"
    page_title = _("Running out")
    active_menu = "pharmacy_alerts"

    def get(self, request):
        typed = request.GET.get("days") or ""
        days = min(int(typed), 730) if typed.isdigit() else NEAR_EXPIRY_DAYS
        return self.page(
            "pharmacy/alerts.html",
            {
                "days": days,
                "low": shelf.running_out(self.store),
                "levels": list(stock.expiring(self.store, days)),
                "can_order": request.user.has_perm("pharmacy.add_purchaseorder"),
            },
        )


# ------------------------------------------------------------------- transfers


class TransferListView(StoreMixin, View):
    permission_required = "pharmacy.view_stocktransfer"
    page_title = _("Transfers")
    active_menu = "pharmacy_transfers"

    def get(self, request):
        rows = (
            StockTransfer.objects.filter(Q(from_store=self.store) | Q(to_store=self.store))
            .select_related("from_store", "to_store", "sent_by")
            .prefetch_related("lines")
        )
        return self.page(
            "pharmacy/transfer_list.html",
            {"transfers": list(rows[:100]), "can_add": request.user.has_perm("pharmacy.add_stocktransfer")},
        )


class LinesView(StoreMixin, View):
    """A heading and a table of lines: an order, a delivery, a transfer."""

    form_class = None
    line_class = None
    template = "pharmacy/lines.html"
    extra = 1
    save_label = _("Save")
    #: The field that makes a line a line. A row without one was left blank.
    line_key = "medicine"
    lines_title, add_label = _("Medicines"), _("Add a medicine")

    def head(self, data=None, **kwargs):
        return self.form_class(data, **self.form_args(), **kwargs)

    def lines(self, data=None, initial=None):
        extra = 0 if initial else self.extra
        return lines_formset(self.line_class, extra=extra)(
            data, initial=initial, prefix="line", form_kwargs=self.form_args()
        )

    def respond(self, form, formset, status=200, **extra):
        return self.page(
            self.template,
            {
                "form": form,
                "formset": formset,
                "save_label": self.save_label,
                "lines_title": self.lines_title,
                "add_label": self.add_label,
                **extra,
            },
            status=status,
        )

    def save(self, request, data, rows):
        raise NotImplementedError

    def handle(self, request, **extra):
        form, formset = self.head(request.POST), self.lines(request.POST)
        if form.is_valid() and formset.is_valid():
            try:
                return self.save(request, form.cleaned_data, line_data(formset, self.line_key))
            except ValidationError as exc:
                form.add_error(None, exc)
        return self.respond(form, formset, status=400, **extra)


class TransferAddView(LinesView):
    permission_required = "pharmacy.add_stocktransfer"
    page_title = _("Send stock to another store")
    active_menu = "pharmacy_transfers"
    form_class, line_class = TransferForm, TransferLineForm
    save_label = _("Send it")

    def head(self, data=None, **kwargs):
        return super().head(data, from_store=self.store, **kwargs)

    def get(self, request):
        return self.respond(self.head(), self.lines())

    def post(self, request):
        return self.handle(request)

    def save(self, request, data, rows):
        transfer = stock.send_transfer(
            from_store=self.store,
            lines=[(row["medicine"], row["units"]) for row in rows],
            actor=request.user,
            **data,
        )
        messages.success(
            request,
            _("%(number)s is on its way. %(store)s must confirm it arrived.")
            % {"number": transfer.number, "store": transfer.to_store},
        )
        return redirect("pharmacy:transfer", pk=transfer.pk)


class TransferDetailView(StoreMixin, View):
    permission_required = "pharmacy.view_stocktransfer"
    active_menu = "pharmacy_transfers"

    def get(self, request, pk):
        transfer = get_object_or_404(
            StockTransfer.objects.select_related("from_store", "to_store", "sent_by", "closed_by"), pk=pk
        )
        return self.page(
            "pharmacy/transfer_detail.html",
            {
                "transfer": transfer,
                "lines": list(transfer.lines.select_related("batch__medicine")),
                "page_title": transfer.number,
                "can_close": request.user.has_perm("pharmacy.change_stocktransfer"),
            },
        )

    def post(self, request, pk):
        if not request.user.has_perm("pharmacy.change_stocktransfer"):
            raise PermissionDenied
        transfer = get_object_or_404(StockTransfer, pk=pk)
        close = stock.receive_transfer if "received" in request.POST else stock.cancel_transfer
        try:
            transfer = close(transfer, actor=request.user)
        except ValidationError as exc:
            _say(request, exc)
        else:
            messages.success(
                request,
                _("%(number)s: %(state)s.")
                % {"number": transfer.number, "state": transfer.get_status_display()},
            )
        return redirect("pharmacy:transfer", pk=pk)


# ---------------------------------------------------------------------- orders


class OrderListView(StoreMixin, View):
    permission_required = "pharmacy.view_purchaseorder"
    page_title = _("Orders and deliveries")
    active_menu = "pharmacy_orders"

    def get(self, request):
        return self.page(
            "pharmacy/order_list.html",
            {
                "orders": list(
                    PurchaseOrder.objects.filter(store=self.store)
                    .select_related("supplier")
                    .prefetch_related("lines")[:100]
                ),
                "receipts": list(
                    GoodsReceipt.objects.filter(store=self.store)
                    .select_related("supplier", "order", "invoice")
                    .prefetch_related("lines")[:50]
                ),
                "returns": list(
                    SupplierReturn.objects.filter(store=self.store).select_related(
                        "supplier", "batch__medicine", "invoice"
                    )[:50]
                ),
                "can_order": request.user.has_perm("pharmacy.add_purchaseorder"),
                "can_receive": request.user.has_perm("pharmacy.add_goodsreceipt"),
            },
        )


class OrderAddView(LinesView):
    permission_required = "pharmacy.add_purchaseorder"
    page_title = _("New order")
    active_menu = "pharmacy_orders"
    form_class, line_class = OrderForm, OrderLineForm
    save_label = _("Save the draft")

    def get(self, request):
        initial = None
        if request.GET.get("from") == "low":
            initial = [self._restock(rule) for rule in shelf.running_out(self.store)]
        return self.respond(self.head(), self.lines(initial=initial))

    @staticmethod
    def _restock(rule):
        """Enough whole packs for what `shelf.running_out` suggests, else the shelf rule's quantity."""
        from .search import _usual_terms

        terms = _usual_terms(rule.medicine)
        size = terms["pack_size"] or 1
        units = getattr(rule, "suggested", None) or rule.reorder_quantity or rule.reorder_level * 2
        return {
            "medicine": rule.medicine,
            "packs": max(-(-units // size), 1),
            "pack_size": size,
            "pack_cost": terms.get("pack_cost"),
        }

    def post(self, request):
        return self.handle(request)

    def save(self, request, data, rows, order=None):
        order = buying.save_order(store=self.store, lines=rows, order=order, actor=request.user, **data)
        messages.success(request, _("%(number)s saved as a draft.") % {"number": order.number})
        return redirect("pharmacy:order", pk=order.pk)


class OrderEditView(OrderAddView):
    permission_required = "pharmacy.change_purchaseorder"
    page_title = _("Change the order")

    @cached_property
    def order(self):
        return get_object_or_404(PurchaseOrder, pk=self.kwargs["pk"], status=OrderStatus.DRAFT)

    def get(self, request, pk):
        order = self.order
        head = {"supplier": order.supplier_id, "expected_on": order.expected_on, "note": order.note}
        rows = [
            {
                "medicine": line.medicine,
                "packs": line.packs,
                "pack_size": line.pack_size,
                "pack_cost": line.pack_cost,
            }
            for line in order.lines.select_related("medicine")
        ]
        return self.respond(self.head(initial=head), self.lines(initial=rows))

    def post(self, request, pk):
        return self.handle(request)

    def save(self, request, data, rows, order=None):
        return super().save(request, data, rows, order=self.order)


def _order(pk):
    return get_object_or_404(
        PurchaseOrder.objects.select_related("supplier", "store__branch", "raised_by").prefetch_related(
            "lines__medicine", "lines__received", "receipts__lines"
        ),
        pk=pk,
    )


class OrderDetailView(StoreMixin, View):
    permission_required = "pharmacy.view_purchaseorder"
    active_menu = "pharmacy_orders"

    def get(self, request, pk):
        order = _order(pk)
        user = request.user
        return self.page(
            "pharmacy/order_detail.html",
            {
                "order": order,
                "page_title": order.number,
                "can_change": user.has_perm("pharmacy.change_purchaseorder"),
                "can_receive": user.has_perm("pharmacy.add_goodsreceipt") and order.is_open,
            },
        )

    def post(self, request, pk):
        if not request.user.has_perm("pharmacy.change_purchaseorder"):
            raise PermissionDenied
        act = buying.send_order if "send" in request.POST else buying.close_order
        try:
            order = act(get_object_or_404(PurchaseOrder, pk=pk), actor=request.user)
        except ValidationError as exc:
            _say(request, exc)
        else:
            messages.success(
                request,
                _("%(number)s: %(state)s.") % {"number": order.number, "state": order.get_status_display()},
            )
        return redirect("pharmacy:order", pk=pk)


class OrderPrintView(DashboardPermissionMixin, TemplateView):
    template_name = "pharmacy/print/order.html"
    permission_required = "pharmacy.view_purchaseorder"

    def get_context_data(self, **kwargs):
        order = _order(self.kwargs["pk"])
        return {**super().get_context_data(**kwargs), "order": order, "page_title": order.number}


class ReceiveView(LinesView):
    """Counting a delivery in, with an order to check it against or without one."""

    permission_required = "pharmacy.add_goodsreceipt"
    page_title = _("Receive a delivery")
    active_menu = "pharmacy_orders"
    form_class, line_class = ReceiptForm, ReceiptLineForm
    save_label = _("Put it on the shelf")

    @cached_property
    def order(self):
        key = self.request.GET.get("order") or self.request.POST.get("order") or ""
        return get_object_or_404(PurchaseOrder, pk=key) if key.isdigit() else None

    def get(self, request):
        order, rows, head = self.order, None, {}
        if order is not None:
            from .search import _usual_terms

            head = {"supplier": order.supplier_id}
            rows = [
                {
                    "medicine": line.medicine,
                    "order_line": line.pk,
                    "packs": line.packs_due,
                    "pack_size": line.pack_size,
                    "pack_cost": line.pack_cost,
                    "sale_price": _usual_terms(line.medicine).get("sale_price"),
                }
                for line in order.lines.select_related("medicine").prefetch_related("received")
                if line.packs_due
            ]
        return self.respond(self.head(initial=head), self.lines(initial=rows), order=order)

    def post(self, request):
        return self.handle(request, order=self.order)

    def save(self, request, data, rows):
        receipt, warnings = buying.receive_goods(
            store=self.store, lines=rows, order=self.order, actor=request.user, **data
        )
        for warning in warnings:
            messages.warning(request, warning)
        messages.success(request, _("%(number)s is on the shelf.") % {"number": receipt.number})
        return redirect("pharmacy:receipt", pk=receipt.pk)


class ReceiptDetailView(StoreMixin, View):
    permission_required = "pharmacy.view_goodsreceipt"
    active_menu = "pharmacy_orders"

    def get(self, request, pk):
        receipt = get_object_or_404(
            GoodsReceipt.objects.select_related(
                "supplier", "store", "order", "invoice", "received_by"
            ).prefetch_related("lines__batch__medicine"),
            pk=pk,
        )
        return self.page(
            "pharmacy/receipt_detail.html",
            {
                "receipt": receipt,
                "page_title": receipt.number,
                "can_invoice": request.user.has_perm("pharmacy.add_supplierinvoice"),
            },
        )


# -------------------------------------------------------------------- invoices


class InvoiceListView(StoreMixin, View):
    permission_required = "pharmacy.view_supplierinvoice"
    page_title = _("Supplier bills")
    active_menu = "pharmacy_invoices"

    def get(self, request):
        invoices = list(
            SupplierInvoice.objects.select_related("supplier").prefetch_related("payments", "returns")
        )
        owed = [invoice for invoice in invoices if invoice.balance > 0]
        show_all = request.GET.get("show") == "all"
        return self.page(
            "pharmacy/invoice_list.html",
            {
                "invoices": invoices if show_all else owed,
                "show_all": show_all,
                "owed": sum(invoice.balance for invoice in owed),
                "overdue": sum(invoice.balance for invoice in owed if invoice.is_overdue),
                "can_add": request.user.has_perm("pharmacy.add_supplierinvoice"),
            },
        )


class InvoiceAddView(StoreMixin, View):
    permission_required = "pharmacy.add_supplierinvoice"
    page_title = _("Enter a supplier's bill")
    active_menu = "pharmacy_invoices"

    def get(self, request):
        key = request.GET.get("receipt") or ""
        receipt = GoodsReceipt.objects.filter(pk=key).first() if key.isdigit() else None
        initial = {}
        if receipt is not None:
            initial = {"supplier": receipt.supplier_id, "receipts": [receipt.pk], "amount": receipt.total}
        return self.page(
            "pharmacy/invoice_form.html", {"form": InvoiceForm(initial=initial, **self.form_args())}
        )

    def post(self, request):
        form = InvoiceForm(request.POST, **self.form_args())
        if form.is_valid():
            try:
                invoice = buying.enter_invoice(actor=request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("Entered. It is due %(day)s.") % {"day": invoice.due_on})
                return redirect("pharmacy:invoice", pk=invoice.pk)
        return self.page("pharmacy/invoice_form.html", {"form": form}, status=400)


class InvoiceDetailView(StoreMixin, View):
    permission_required = "pharmacy.view_supplierinvoice"
    active_menu = "pharmacy_invoices"

    def respond(self, invoice, form=None, status=200):
        return self.page(
            "pharmacy/invoice_detail.html",
            {
                "invoice": invoice,
                "form": form or PaymentForm(initial={"amount": invoice.balance}, **self.form_args()),
                "page_title": f"{invoice.supplier} {invoice.invoice_no}",
                "can_pay": self.request.user.has_perm("pharmacy.add_supplierpayment") and invoice.balance > 0,
            },
            status=status,
        )

    def _invoice(self, pk):
        return get_object_or_404(
            SupplierInvoice.objects.select_related("supplier", "entered_by").prefetch_related(
                "payments__mode", "payments__paid_by", "returns__batch__medicine", "receipts__lines"
            ),
            pk=pk,
        )

    def get(self, request, pk):
        return self.respond(self._invoice(pk))

    def post(self, request, pk):
        if not request.user.has_perm("pharmacy.add_supplierpayment"):
            raise PermissionDenied
        invoice = self._invoice(pk)
        form = PaymentForm(request.POST, **self.form_args())
        if form.is_valid():
            try:
                buying.pay_invoice(invoice, actor=request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("Payment recorded."))
                return redirect("pharmacy:invoice", pk=pk)
        return self.respond(invoice, form, status=400)


# --------------------------------------------------------------------- reports


class DayBookView(StoreMixin, View):
    permission_required = "pharmacy.report_sale"
    page_title = _("Day book")
    active_menu = "pharmacy_daybook"

    def get(self, request):
        day = _day(request.GET.get("day"))
        return self.page(
            "pharmacy/day_book.html",
            {
                "day": day,
                "before": day - timedelta(days=1),
                "after": day + timedelta(days=1),
                "book": reports.day_book(self.store, day),
            },
        )


class RangeMixin:
    def range(self):
        today = timezone.localdate()
        start = _day(self.request.GET.get("from"), today.replace(day=1))
        end = _day(self.request.GET.get("to"), today)
        return (start, end) if start <= end else (end, start)


class MarginView(RangeMixin, StoreMixin, View):
    permission_required = "pharmacy.report_sale"
    page_title = _("Margins")
    active_menu = "pharmacy_margins"

    def get(self, request):
        start, end = self.range()
        rows, totals = reports.margins(self.store, start, end)
        return self.page(
            "pharmacy/margins.html", {"start": start, "end": end, "rows": rows, "totals": totals}
        )


class ControlledView(RangeMixin, StoreMixin, View):
    permission_required = "pharmacy.view_stockmove"
    page_title = _("Controlled drugs register")
    active_menu = "pharmacy_controlled"

    def get(self, request):
        start, end = self.range()
        return self.page(
            "pharmacy/controlled.html",
            {"start": start, "end": end, "moves": reports.controlled_register(self.store, start, end)},
        )
