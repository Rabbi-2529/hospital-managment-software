"""The storeroom screens, and the asset register."""

from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, F, OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardPermissionMixin
from apps.lab import barcode
from apps.pharmacy import views as pharmacy_views

from . import assets, stock
from .forms import (
    AssetForm,
    AssetMoveForm,
    ContractForm,
    CorrectForm,
    CountForm,
    DisposeForm,
    FaultForm,
    JobDoneForm,
    JobForm,
    OpeningForm,
    ReceiptForm,
    ReceiptLineForm,
    RequisitionForm,
    RequisitionLineForm,
    RuleForm,
    TransferForm,
)
from .models import (
    Asset,
    AssetCategory,
    AssetStatus,
    CountStatus,
    Item,
    ItemIssue,
    ItemLevel,
    ItemReceipt,
    MaintenanceJob,
    Requisition,
    RequisitionStatus,
    ServiceContract,
    StockCount,
    Storeroom,
)

_say = pharmacy_views._say
_day = pharmacy_views._day


def _whole(text):
    """A number typed into a table cell, or None."""
    text = (text or "").strip()
    return int(text) if text.isdigit() and len(text) < 8 else None


def _open(name):
    return DataTableColumn(
        "actions",
        searchable=False,
        orderable=False,
        title="",
        render=lambda o, v: reverse(name, kwargs={"pk": o.pk}),
    )


def _badge(name="status", title="State"):
    return DataTableColumn(
        name,
        title=title,
        searchable=False,
        render=lambda o, v: {"label": o.get_status_display(), "css": o.status_class},
    )


class StoreMixin(pharmacy_views.StoreMixin):
    """The pharmacy's way of remembering which store you are in, for storerooms."""

    session_key = "inventory_store"
    home_label, home_url = _("Inventory"), "inventory:home"
    home_permission = "inventory.view_itemlevel"
    no_store_template = "inventory/no_store.html"

    @cached_property
    def stores(self):
        rows = Storeroom.objects.active().select_related("branch")
        if self.request.branch is not None:
            rows = rows.filter(branch=self.request.branch)
        return list(rows)


class LinesView(StoreMixin, pharmacy_views.LinesView):
    line_key = "item"
    lines_title, add_label = _("Items"), _("Add an item")


class PagesMixin(DashboardPermissionMixin):
    """A screen about one thing, with a way back to the list it came from."""

    def page(self, template, context, status=200):
        return render(self.request, template, {"active_menu": self.active_menu, **context}, status=status)


# ------------------------------------------------------------------------ home


class HomeView(StoreMixin, View):
    permission_required = "inventory.view_itemlevel"
    page_title = _("Inventory")
    active_menu = "inventory"

    def get(self, request):
        sees_assets = request.user.has_perm("inventory.view_asset")
        low = stock.low_stock(self.store)
        mine = Requisition.objects.filter(store=self.store).select_related("department", "asked_by")
        return self.page(
            "inventory/home.html",
            {
                "breadcrumbs": [],
                "low": low[:12],
                "low_count": len(low),
                "to_approve": list(mine.to_approve()[:12]),
                "approve_count": mine.to_approve().count(),
                "to_issue": list(mine.to_issue()[:12]),
                "issue_count": mine.to_issue().count(),
                "value": stock.stock_value(self.store),
                "attention": assets.needs_attention() if sees_assets else None,
            },
        )


# ----------------------------------------------------------------------- stock


class StockTable(StoreMixin, ServerSideDataTableView):
    model = Item
    permission_required = "inventory.view_itemlevel"
    export_filename = "store-stock"
    default_order = ("name",)
    columns = [
        DataTableColumn("name", title="Item"),
        DataTableColumn("code", title="Code"),
        DataTableColumn("category", field="category__name", title="Category"),
        DataTableColumn("shelf", title="Shelf", searchable=False),
        DataTableColumn("held", title="In stock", searchable=False),
        DataTableColumn("unit", field="unit__name", title="Unit", searchable=False),
        DataTableColumn("least", title="Minimum", searchable=False),
        DataTableColumn("state", title="", orderable=False, searchable=False, render=lambda o, v: v.state(o)),
        _open("inventory:card"),
    ]

    @staticmethod
    def state(row):
        if not row.held:
            return {"label": _("None left"), "css": "badge-danger" if row.least else "badge-muted"}
        if row.least and row.held <= row.least:
            return {"label": _("Low"), "css": "badge-warning"}
        return {"label": _("In stock"), "css": "badge-success"}

    def get_base_queryset(self):
        level = ItemLevel.objects.filter(store=self.store, item=OuterRef("pk"))
        rows = (
            Item.objects.active()
            .select_related("category", "unit")
            .annotate(
                held=Coalesce(Subquery(level.values("quantity")[:1]), 0),
                least=Coalesce(Subquery(level.values("min_level")[:1]), 0),
                shelf=Subquery(level.values("location")[:1]),
            )
        )
        wanted = self.request.GET.get("show")
        if wanted == "held":
            return rows.filter(held__gt=0)
        if wanted == "low":
            return rows.filter(least__gt=0, held__lte=F("least"))
        return rows


class StockListView(StoreMixin, View):
    permission_required = "inventory.view_itemlevel"
    page_title = _("Store stock")
    active_menu = "inventory_stock"

    def get(self, request):
        return self.page("inventory/stock_list.html", {"show": request.GET.get("show", "")})


class CardView(StoreMixin, View):
    """One item in one storeroom: the ledger, and everything that can be done to it."""

    permission_required = "inventory.view_itemlevel"
    active_menu = "inventory_stock"
    ACTIONS = ("rule", "correct", "transfer")

    def respond(self, request, item, status=200, **forms):
        level = ItemLevel.objects.filter(store=self.store, item=item).first()
        level = level or ItemLevel(store=self.store, item=item)
        args = {"tenant": request.tenant}
        return self.page(
            "inventory/card.html",
            {
                "item": item,
                "level": level,
                "elsewhere": list(
                    ItemLevel.objects.filter(item=item, quantity__gt=0)
                    .exclude(store=self.store)
                    .select_related("store")
                ),
                "moves": list(
                    item.moves.filter(store=self.store).select_related("department", "moved_by")[:100]
                ),
                "weekly": stock.weekly_use(self.store, item),
                "can_adjust": request.user.has_perm("inventory.adjust_itemlevel"),
                "can_see_cost": request.user.has_perm("inventory.view_itemreceipt"),
                "rule_form": RuleForm(instance=level, **args),
                "correct_form": CorrectForm(store=self.store, **args),
                "transfer_form": TransferForm(store=self.store, **args),
                "page_title": item.name,
                **forms,
            },
            status=status,
        )

    def get(self, request, pk):
        return self.respond(
            request, get_object_or_404(Item.objects.select_related("category", "unit"), pk=pk)
        )

    def post(self, request, pk):
        if not request.user.has_perm("inventory.adjust_itemlevel"):
            raise PermissionDenied
        item = get_object_or_404(Item.objects.select_related("category", "unit"), pk=pk)
        action = next((name for name in self.ACTIONS if name in request.POST), "correct")
        args = {"tenant": request.tenant}
        if action == "rule":
            level, _made = ItemLevel.objects.get_or_create(tenant=request.tenant, store=self.store, item=item)
            form = RuleForm(request.POST, instance=level, **args)
        else:
            form = (TransferForm if action == "transfer" else CorrectForm)(
                request.POST, store=self.store, **args
            )
        if form.is_valid():
            try:
                self.act(action, item, form, request.user)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("Saved."))
                return redirect("inventory:card", pk=pk)
        return self.respond(request, item, status=400, **{f"{action}_form": form})

    def act(self, action, item, form, actor):
        if action == "rule":
            form.save()
        elif action == "transfer":
            stock.transfer(from_store=self.store, item=item, actor=actor, **form.cleaned_data)
        else:
            stock.correct(self.store, item=item, actor=actor, **form.cleaned_data)


class OpeningView(StoreMixin, View):
    permission_required = "inventory.adjust_itemlevel"
    page_title = _("Opening stock")
    active_menu = "inventory_stock"

    def get(self, request):
        form = OpeningForm(initial={"item": request.GET.get("item")}, **self.form_args())
        return self.page("inventory/opening.html", {"form": form})

    def post(self, request):
        form = OpeningForm(request.POST, **self.form_args())
        if form.is_valid():
            try:
                row = stock.add_opening_stock(self.store, actor=request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(
                    request, _("%(item)s: %(left)d in stock.") % {"item": row.item, "left": row.balance}
                )
                return redirect("inventory:opening")
        return self.page("inventory/opening.html", {"form": form}, status=400)


class ItemLabelView(DashboardPermissionMixin, TemplateView):
    """Shelf or pack labels, as many as asked for."""

    template_name = "inventory/print/labels.html"
    permission_required = "inventory.view_item"

    def get_context_data(self, **kwargs):
        item = get_object_or_404(Item.objects.select_related("unit"), pk=self.kwargs["pk"])
        copies = min(max(_whole(self.request.GET.get("copies")) or 1, 1), 100)
        label = _label(item.name, item.scan_code, str(item.unit or ""))
        return {
            **super().get_context_data(**kwargs),
            "labels": [label] * copies,
            "page_title": item.name,
        }


def _label(title, code, note=""):
    return {"title": title, "code": code, "note": note, "bars": barcode.bars(code)}


# ------------------------------------------------------------------ deliveries


class ReceiptTable(StoreMixin, ServerSideDataTableView):
    model = ItemReceipt
    permission_required = "inventory.view_itemreceipt"
    export_filename = "store-deliveries"
    default_order = ("-received_at",)
    columns = [
        DataTableColumn("number", title="No."),
        DataTableColumn("received_at", title="When"),
        DataTableColumn("supplier", field="supplier__name", title="Supplier"),
        DataTableColumn("challan_no", title="Delivery note"),
        DataTableColumn(
            "total", title="Cost", orderable=False, searchable=False, render=lambda o, v: o.total
        ),
        _open("inventory:receipt"),
    ]

    def get_base_queryset(self):
        rows = ItemReceipt.objects.filter(store=self.store)
        return rows.select_related("supplier").prefetch_related("lines")


class ReceiptListView(StoreMixin, View):
    permission_required = "inventory.view_itemreceipt"
    page_title = _("Deliveries")
    active_menu = "inventory_receipts"

    def get(self, request):
        return self.page("inventory/receipt_list.html", {})


class ReceiptAddView(LinesView):
    permission_required = "inventory.add_itemreceipt"
    page_title = _("Count in a delivery")
    active_menu = "inventory_receipts"
    form_class, line_class = ReceiptForm, ReceiptLineForm
    save_label = _("Put it in stock")

    def get(self, request):
        return self.respond(self.head(), self.lines())

    def post(self, request):
        return self.handle(request)

    def save(self, request, data, rows):
        receipt = stock.receive(self.store, rows, actor=request.user, **data)
        messages.success(request, _("%(number)s is in stock.") % {"number": receipt})
        return redirect("inventory:receipt", pk=receipt.pk)


class ReceiptDetailView(PagesMixin, View):
    permission_required = "inventory.view_itemreceipt"
    active_menu = "inventory_receipts"

    def get(self, request, pk):
        receipt = get_object_or_404(
            ItemReceipt.objects.select_related("store", "supplier", "received_by").prefetch_related(
                "lines__item__unit"
            ),
            pk=pk,
        )
        return self.page(
            "inventory/receipt_detail.html",
            {
                "receipt": receipt,
                "page_title": receipt.number,
                "breadcrumbs": [
                    {"label": _("Deliveries"), "url": reverse("inventory:receipts")},
                    {"label": receipt.number},
                ],
            },
        )


# ---------------------------------------------------------------- requisitions


class RequisitionTable(StoreMixin, ServerSideDataTableView):
    model = Requisition
    permission_required = "inventory.view_requisition"
    export_filename = "requisitions"
    default_order = ("-asked_at",)
    columns = [
        DataTableColumn("number", title="No."),
        DataTableColumn("asked_at", title="Asked"),
        DataTableColumn("department", field="department__name", title="For"),
        DataTableColumn("asked_by", field="asked_by__full_name", title="By"),
        DataTableColumn("needed_by", title="Needed by", searchable=False),
        _badge(),
        _open("inventory:requisition"),
    ]
    SHOW = {
        "approve": lambda rows, user: rows.to_approve(),
        "issue": lambda rows, user: rows.to_issue(),
        "mine": lambda rows, user: rows.filter(asked_by=user),
    }

    def get_base_queryset(self):
        rows = Requisition.objects.filter(store=self.store).select_related("department", "asked_by")
        show = self.SHOW.get(self.request.GET.get("show"))
        return show(rows, self.request.user) if show else rows


class RequisitionListView(StoreMixin, View):
    permission_required = "inventory.view_requisition"
    page_title = _("Requisitions")
    active_menu = "inventory_requisitions"

    def get(self, request):
        return self.page("inventory/requisition_list.html", {"show": request.GET.get("show", "")})


class RequisitionAddView(LinesView):
    permission_required = "inventory.add_requisition"
    page_title = _("Ask the store for something")
    active_menu = "inventory_requisitions"
    form_class, line_class = RequisitionForm, RequisitionLineForm
    save_label = _("Send the request")

    def head(self, data=None, **kwargs):
        return super().head(data, store=self.store, **kwargs)

    def get(self, request):
        return self.respond(self.head(), self.lines())

    def post(self, request):
        return self.handle(request)

    def save(self, request, data, rows):
        row = stock.ask(
            store=self.store,
            lines=[(line["item"], line["quantity"]) for line in rows],
            actor=request.user,
            **data,
        )
        messages.success(request, _("%(number)s has been sent for approval.") % {"number": row})
        return redirect(row)


class RequisitionDetailView(PagesMixin, View):
    permission_required = "inventory.view_requisition"
    active_menu = "inventory_requisitions"
    NEEDS = {
        "approve": "inventory.approve_requisition",
        "refuse": "inventory.approve_requisition",
        "issue": "inventory.issue_requisition",
        "close": "inventory.issue_requisition",
    }

    def _get(self, pk):
        return get_object_or_404(
            Requisition.objects.select_related("store__branch", "department", "asked_by", "decided_by"), pk=pk
        )

    def respond(self, request, row, status=200, typed=None):
        held = dict(
            ItemLevel.objects.filter(store=row.store, item__in=row.lines.values("item")).values_list(
                "item", "quantity"
            )
        )
        lines = list(row.lines.select_related("item__unit"))
        for line in lines:
            line.held = held.get(line.item_id, 0)
            # What the box starts at: all they asked for, or all that can be handed over.
            line.ready = min(line.outstanding, line.held) if row.can_issue else line.asked
            if typed is not None:
                line.ready = typed.get(f"line-{line.pk}", line.ready)
        user = request.user
        waiting = row.status == RequisitionStatus.ASKED
        return self.page(
            "inventory/requisition_detail.html",
            {
                "row": row,
                "lines": lines,
                "issues": list(row.issues.select_related("issued_by").prefetch_related("lines__item")),
                "is_mine": row.asked_by_id == user.pk,
                "can_approve": waiting
                and row.asked_by_id != user.pk
                and user.has_perm("inventory.approve_requisition"),
                "can_issue": row.can_issue and user.has_perm("inventory.issue_requisition"),
                "can_withdraw": waiting
                and (row.asked_by_id == user.pk or user.has_perm("inventory.approve_requisition")),
                "typed": typed or {},
                "page_title": row.number,
                "breadcrumbs": [
                    {"label": _("Requisitions"), "url": reverse("inventory:requisitions")},
                    {"label": row.number},
                ],
            },
            status=status,
        )

    def get(self, request, pk):
        return self.respond(request, self._get(pk))

    def post(self, request, pk):
        row = self._get(pk)
        action = request.POST.get("action", "")
        needs = self.NEEDS.get(action)
        if needs and not request.user.has_perm(needs):
            raise PermissionDenied
        note = request.POST.get("note", "")
        try:
            if action in ("approve", "issue"):
                quantities = self.quantities(request, row)
            if action == "approve":
                stock.decide(row, quantities=quantities, note=note, actor=request.user)
                messages.success(request, _("Approved. The store can hand it over."))
            elif action == "refuse":
                stock.decide(row, approve=False, note=note, actor=request.user)
                messages.success(request, _("Refused."))
            elif action == "issue":
                who = request.POST.get("received_by_name", "")
                done = stock.issue(row, quantities=quantities, received_by_name=who, actor=request.user)
                messages.success(request, _("%(number)s has been handed over.") % {"number": done})
            elif action == "close":
                stock.close_short(row, note=note, actor=request.user)
                messages.success(request, _("Closed."))
            elif action == "withdraw":
                if row.asked_by_id != request.user.pk and not request.user.has_perm(
                    "inventory.approve_requisition"
                ):
                    raise PermissionDenied
                stock.withdraw(row, actor=request.user)
                messages.success(request, _("Withdrawn."))
        except ValidationError as exc:
            _say(request, exc)
            return self.respond(request, self._get(pk), status=400, typed=request.POST)
        return redirect(row)

    @staticmethod
    def quantities(request, row):
        found = {}
        for line in row.lines.all():
            text = request.POST.get(f"line-{line.pk}", "").strip()
            number = _whole(text) if text else 0
            if number is None:
                raise stock.InventoryError(_("Enter whole numbers."))
            found[line.pk] = number
        return found


class IssuePrintView(DashboardPermissionMixin, TemplateView):
    template_name = "inventory/print/issue.html"
    permission_required = "inventory.view_requisition"

    def get_context_data(self, **kwargs):
        issue = get_object_or_404(
            ItemIssue.objects.select_related(
                "requisition__department", "requisition__store", "issued_by"
            ).prefetch_related("lines__item__unit"),
            pk=self.kwargs["pk"],
        )
        return {**super().get_context_data(**kwargs), "issue": issue, "page_title": issue.number}


# ---------------------------------------------------------------- stock counts


class CountListView(StoreMixin, View):
    permission_required = "inventory.view_stockcount"
    page_title = _("Stock counts")
    active_menu = "inventory_counts"

    def respond(self, form, status=200):
        counts = list(
            StockCount.objects.filter(store=self.store)
            .select_related("category", "started_by", "closed_by")
            .prefetch_related("lines")[:60]
        )
        for count in counts:
            lines = list(count.lines.all())
            count.items = len(lines)
            count.out = sum(1 for line in lines if line.variance)
            count.worth = sum((line.variance_value or 0) for line in lines)
        return self.page(
            "inventory/count_list.html",
            {
                "counts": counts,
                "form": form,
                "can_start": self.request.user.has_perm("inventory.add_stockcount"),
                "open_count": next((c for c in counts if c.status == CountStatus.OPEN), None),
            },
            status=status,
        )

    def get(self, request):
        return self.respond(CountForm(**self.form_args()))

    def post(self, request):
        if not request.user.has_perm("inventory.add_stockcount"):
            raise PermissionDenied
        form = CountForm(request.POST, **self.form_args())
        if form.is_valid():
            try:
                count = stock.start_count(self.store, actor=request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                return redirect("inventory:count", pk=count.pk)
        return self.respond(form, status=400)


class CountDetailView(PagesMixin, View):
    permission_required = "inventory.view_stockcount"
    active_menu = "inventory_counts"

    def _get(self, pk):
        return get_object_or_404(StockCount.objects.select_related("store", "category", "started_by"), pk=pk)

    def respond(self, request, count, status=200):
        lines = list(count.lines.select_related("item__unit", "counted_by"))
        return self.page(
            "inventory/count_detail.html",
            {
                "count": count,
                "lines": lines,
                "left": sum(1 for line in lines if line.counted is None),
                "worth": sum((line.variance_value or 0) for line in lines),
                "is_open": count.status == CountStatus.OPEN,
                "can_count": request.user.has_perm("inventory.change_stockcount"),
                "can_close": request.user.has_perm("inventory.close_stockcount"),
                "page_title": count.number,
                "breadcrumbs": [
                    {"label": _("Stock counts"), "url": reverse("inventory:counts")},
                    {"label": count.number},
                ],
            },
            status=status,
        )

    def get(self, request, pk):
        return self.respond(request, self._get(pk))

    def post(self, request, pk):
        count = self._get(pk)
        closing = "close" in request.POST or "abandon" in request.POST
        if not request.user.has_perm(
            "inventory.close_stockcount" if closing else "inventory.change_stockcount"
        ):
            raise PermissionDenied
        try:
            if "abandon" in request.POST:
                stock.abandon_count(count, actor=request.user)
                messages.success(request, _("Abandoned. The stock has not changed."))
                return redirect("inventory:counts")
            if request.user.has_perm("inventory.change_stockcount"):
                stock.record_count(count, figures=self.figures(request, count), actor=request.user)
            if closing:
                stock.close_count(count, actor=request.user)
                messages.success(request, _("Closed. The stock now matches the count."))
            else:
                messages.success(request, _("Saved."))
        except ValidationError as exc:
            _say(request, exc)
            return self.respond(request, self._get(pk), status=400)
        return redirect("inventory:count", pk=pk)

    @staticmethod
    def figures(request, count):
        found = {}
        for pk in count.lines.values_list("pk", flat=True):
            if f"counted-{pk}" not in request.POST:
                continue
            text = request.POST[f"counted-{pk}"].strip()
            number = _whole(text)
            if text and number is None:
                raise stock.InventoryError(_("Enter whole numbers."))
            found[pk] = (number, request.POST.get(f"reason-{pk}", ""))
        return found


class CountSheetView(DashboardPermissionMixin, TemplateView):
    """The list to walk round with. It does not say what the book expects."""

    template_name = "inventory/print/count_sheet.html"
    permission_required = "inventory.view_stockcount"

    def get_context_data(self, **kwargs):
        count = get_object_or_404(
            StockCount.objects.select_related("store", "category"), pk=self.kwargs["pk"]
        )
        shelf = ItemLevel.objects.filter(store=count.store, item=OuterRef("item"))
        lines = count.lines.select_related("item__unit").annotate(
            shelf=Subquery(shelf.values("location")[:1])
        )
        return {
            **super().get_context_data(**kwargs),
            "count": count,
            "lines": lines.order_by("shelf", "item__name"),
            "page_title": count.number,
        }


class UseReportView(StoreMixin, View):
    permission_required = "inventory.view_itemreceipt"
    page_title = _("Used by each department")
    active_menu = "inventory_use"

    def get(self, request):
        today = timezone.localdate()
        end = _day(request.GET.get("to"), today)
        start = min(_day(request.GET.get("from"), today.replace(day=1)), end)
        rows, total = stock.used_by_department(self.store, start, end)
        return self.page(
            "inventory/use_report.html", {"rows": rows, "total": total, "start": start, "end": end}
        )


# ---------------------------------------------------------------------- assets


class AssetTable(ServerSideDataTableView):
    model = Asset
    permission_required = "inventory.view_asset"
    export_filename = "assets"
    default_order = ("name",)
    columns = [
        DataTableColumn("number", title="Tag"),
        DataTableColumn("name", title="What"),
        DataTableColumn("make", title="Make"),
        DataTableColumn("serial_no", title="Serial"),
        DataTableColumn("category", field="category__name", title="Category"),
        DataTableColumn("department", field="department__name", title="Department"),
        DataTableColumn("place", title="Where"),
        DataTableColumn("cost", title="Cost", searchable=False),
        DataTableColumn(
            "worth",
            title="Worth now",
            orderable=False,
            searchable=False,
            render=lambda o, v: assets.value_on(o),
        ),
        _badge(),
        _open("inventory:asset"),
    ]

    def get_base_queryset(self):
        rows = Asset.objects.select_related("category", "department")
        if self.request.branch is not None:
            rows = rows.filter(branch=self.request.branch)
        show = self.request.GET.get("show")
        return rows.filter(status=show) if show in AssetStatus.values else rows.held()


class AssetListView(PagesMixin, View):
    permission_required = "inventory.view_asset"
    active_menu = "assets"

    def get(self, request):
        return self.page(
            "inventory/asset_list.html",
            {
                "page_title": _("Assets"),
                "show": request.GET.get("show", ""),
                "states": AssetStatus.choices,
                "attention": assets.needs_attention(),
            },
        )


class AssetFormView(PagesMixin, View):
    active_menu = "assets"

    def respond(self, form, asset=None, status=200):
        title = asset.name if asset else _("Put something on the register")
        kinds = AssetCategory.objects.active()
        return self.page(
            "inventory/asset_form.html",
            {
                "form": form,
                "asset": asset,
                # Picking a category fills in how that kind of thing usually ages.
                "kinds": {
                    str(kind.pk): {
                        "method": kind.method,
                        "life_years": kind.life_years,
                        "rate": str(kind.rate),
                    }
                    for kind in kinds
                },
                "page_title": title,
                "breadcrumbs": [
                    {"label": _("Assets"), "url": reverse("inventory:assets")},
                    {"label": title},
                ],
            },
            status=status,
        )


class AssetAddView(AssetFormView):
    permission_required = "inventory.add_asset"

    def get(self, request):
        initial = {"branch": request.branch, "bought_on": timezone.localdate()}
        return self.respond(AssetForm(tenant=request.tenant, initial=initial))

    def post(self, request):
        form = AssetForm(request.POST, tenant=request.tenant)
        if form.is_valid():
            asset = form.save(commit=False)
            try:
                assets.register_asset(asset, actor=request.user)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("Tagged %(number)s.") % {"number": asset.number})
                return redirect(asset)
        return self.respond(form, status=400)


class AssetEditView(AssetFormView):
    permission_required = "inventory.change_asset"

    def get(self, request, pk):
        asset = get_object_or_404(Asset.objects.held(), pk=pk)
        return self.respond(AssetForm(instance=asset, tenant=request.tenant), asset)

    def post(self, request, pk):
        asset = get_object_or_404(Asset.objects.held(), pk=pk)
        form = AssetForm(request.POST, instance=asset, tenant=request.tenant)
        if form.is_valid():
            form.save()
            messages.success(request, _("Saved."))
            return redirect(asset)
        return self.respond(form, asset, status=400)


class AssetDetailView(PagesMixin, View):
    permission_required = "inventory.view_asset"
    active_menu = "assets"
    ACTIONS = {
        "move": (AssetMoveForm, "inventory.change_asset", _("Moved.")),
        "job": (JobForm, "inventory.add_maintenancejob", _("Written down.")),
        "done": (JobDoneForm, "inventory.change_maintenancejob", _("Job finished.")),
        "dispose": (DisposeForm, "inventory.dispose_asset", _("Taken off the books.")),
    }

    def _get(self, pk):
        return get_object_or_404(
            Asset.objects.select_related("category", "department", "branch", "supplier", "gone_by"), pk=pk
        )

    def respond(self, request, asset, status=200, done_for=None, **bound):
        args = {"tenant": request.tenant}
        jobs = list(asset.jobs.select_related("reported_by"))
        for job in jobs:
            same = done_for == job.pk and "done_form" in bound
            job.form = bound["done_form"] if same else JobDoneForm(**args)
        forms = {f"{name}_form": spec[0](**args) for name, spec in self.ACTIONS.items()}
        return self.page(
            "inventory/asset_detail.html",
            {
                "asset": asset,
                "value": assets.value_on(asset),
                "schedule": assets.schedule(asset),
                "gain": assets.gain_on_disposal(asset),
                "jobs": jobs,
                "spent": sum(job.cost for job in jobs),
                "moves": list(asset.moves.select_related("department", "moved_by")[:30]),
                "contracts": list(asset.contracts.select_related("supplier")),
                "is_held": asset.status != AssetStatus.GONE,
                "done_for": done_for,
                "today": timezone.localdate(),
                "page_title": asset.name,
                "breadcrumbs": [
                    {"label": _("Assets"), "url": reverse("inventory:assets")},
                    {"label": asset.number},
                ],
                **forms,
                **bound,
            },
            status=status,
        )

    def get(self, request, pk):
        return self.respond(request, self._get(pk))

    def post(self, request, pk):
        asset = self._get(pk)
        action = request.POST.get("action")
        if action not in self.ACTIONS:
            return redirect(asset)
        form_class, needs, said = self.ACTIONS[action]
        if not request.user.has_perm(needs):
            raise PermissionDenied
        job_pk = _whole(request.POST.get("job"))
        form = form_class(request.POST, tenant=request.tenant)
        if form.is_valid():
            data = form.cleaned_data
            try:
                if action == "move":
                    assets.move_asset(asset, actor=request.user, **data)
                elif action == "job":
                    assets.report_job(asset, actor=request.user, **data)
                elif action == "done":
                    job = get_object_or_404(MaintenanceJob, pk=job_pk, asset=asset)
                    assets.finish_job(job, actor=request.user, **{**data, "cost": data["cost"] or 0})
                else:
                    assets.dispose(asset, actor=request.user, **data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, said)
                return redirect(asset)
        return self.respond(request, self._get(pk), status=400, done_for=job_pk, **{f"{action}_form": form})


class AssetTagView(DashboardPermissionMixin, TemplateView):
    template_name = "inventory/print/labels.html"
    permission_required = "inventory.view_asset"

    def get_context_data(self, **kwargs):
        asset = get_object_or_404(Asset.objects.select_related("department"), pk=self.kwargs["pk"])
        return {
            **super().get_context_data(**kwargs),
            "labels": [_label(asset.name, asset.number, asset.serial_no)],
            "page_title": asset.number,
        }


class RegisterView(PagesMixin, View):
    """What everything cost and what it is worth: the page the auditor asks for."""

    permission_required = "inventory.view_asset"
    active_menu = "asset_register"

    def get(self, request):
        held = Asset.objects.held().select_related("category")
        if request.branch is not None:
            held = held.filter(branch=request.branch)
        rows, total = assets.register_totals(held)
        year = timezone.localdate() - timedelta(days=365)
        gone = Asset.objects.filter(gone_on__gte=year).select_related("category").order_by("-gone_on")
        for asset in gone:
            asset.gain = assets.gain_on_disposal(asset)
        return self.page(
            "inventory/register.html",
            {"rows": rows, "total": total, "gone": gone, "page_title": _("What the assets are worth")},
        )


class JobListView(PagesMixin, View):
    """Everything broken or being serviced, longest down first."""

    permission_required = "inventory.view_maintenancejob"
    active_menu = "maintenance"

    def get(self, request):
        return self.respond(request, FaultForm(tenant=request.tenant, branch=request.branch))

    def post(self, request):
        if not request.user.has_perm("inventory.add_maintenancejob"):
            raise PermissionDenied
        form = FaultForm(request.POST, tenant=request.tenant, branch=request.branch)
        if form.is_valid():
            try:
                job = assets.report_job(actor=request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("%(asset)s has been reported.") % {"asset": job.asset})
                return redirect("inventory:jobs")
        return self.respond(request, form, status=400)

    def respond(self, request, form, status=200):
        rows = MaintenanceJob.objects.select_related("asset__department", "reported_by")
        waiting = rows.filter(done_at__isnull=True).order_by("-stops_use", "reported_at")
        covered = ServiceContract.objects.filter(
            assets=OuterRef("asset"), starts_on__lte=timezone.localdate(), ends_on__gte=timezone.localdate()
        )
        return self.page(
            "inventory/job_list.html",
            {
                "form": form,
                "waiting": list(waiting.annotate(has_contract=Exists(covered))),
                "done": list(rows.filter(done_at__isnull=False).order_by("-done_at")[:40]),
                "due": assets.needs_attention()["services"],
                "today": timezone.localdate(),
                "page_title": _("Maintenance"),
            },
            status=status,
        )


class ContractListView(PagesMixin, View):
    permission_required = "inventory.view_servicecontract"
    active_menu = "contracts"

    def get(self, request):
        today = timezone.localdate()
        rows = ServiceContract.objects.select_related("supplier").prefetch_related("assets")
        return self.page(
            "inventory/contract_list.html",
            {
                "running": list(rows.filter(ends_on__gte=today)),
                "ended": list(rows.filter(ends_on__lt=today).order_by("-ends_on")[:40]),
                "soon": today + timedelta(days=45),
                "page_title": _("Service contracts"),
            },
        )


class ContractFormView(PagesMixin, View):
    active_menu = "contracts"

    def get_permission_required(self):
        verb = "change" if "pk" in self.kwargs else "add"
        return [f"inventory.{verb}_servicecontract"]

    def contract(self):
        return get_object_or_404(ServiceContract, pk=self.kwargs["pk"]) if "pk" in self.kwargs else None

    def respond(self, form, status=200):
        title = _("Service contract")
        return self.page(
            "inventory/contract_form.html",
            {
                "form": form,
                "page_title": title,
                "breadcrumbs": [
                    {"label": _("Service contracts"), "url": reverse("inventory:contracts")},
                    {"label": title},
                ],
            },
            status=status,
        )

    def get(self, request, **kwargs):
        initial = {"assets": [request.GET["asset"]]} if request.GET.get("asset", "").isdigit() else {}
        return self.respond(ContractForm(instance=self.contract(), initial=initial, tenant=request.tenant))

    def post(self, request, **kwargs):
        contract = self.contract()
        form = ContractForm(request.POST, instance=contract, tenant=request.tenant)
        if form.is_valid():
            if contract is None:
                form.instance.added_by = request.user
            form.save()
            messages.success(request, _("Saved."))
            return redirect("inventory:contracts")
        return self.respond(form, status=400)
