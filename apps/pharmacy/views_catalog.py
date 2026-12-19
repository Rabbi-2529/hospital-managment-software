"""DGDA's register, picked from; and barcode labels for what is on the shelf."""

from django.contrib import messages
from django.db.models import Q
from django.shortcuts import redirect
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django.views.generic import TemplateView, View

from apps.catalog import services as catalog
from apps.catalog.models import CatalogMedicine
from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardPermissionMixin
from apps.core.pages import SectionMixin
from apps.lab import barcode
from apps.masters.models import DoseForm, Medicine

from .models import ShelfRule

#: At most this many ticked at once: one press must not add the whole register.
MOST_AT_ONCE = 200
MOST_LABELS = 200


class PharmacySection(SectionMixin):
    section = (_("Pharmacy"), "pharmacy:home")
    section_permission = "pharmacy.view_stocklevel"


# ------------------------------------------------------------------- catalogue


class CatalogView(PharmacySection, View):
    permission_required = "masters.add_medicine"
    page_title = _("Medicine catalogue")
    active_menu = "pharmacy_catalog"

    def get(self, request):
        return self.page(
            "pharmacy/catalog.html",
            {
                "registered": CatalogMedicine.objects.filter(is_active=True).count(),
                "ours": Medicine.objects.exclude(catalog_ref=None).count(),
                "most": MOST_AT_ONCE,
                "forms": DoseForm.choices,
            },
        )


class CatalogTable(ServerSideDataTableView):
    model = CatalogMedicine
    permission_required = "masters.add_medicine"
    export_filename = "medicine-catalogue"
    default_order = ("brand_name", "strength")
    columns = [
        DataTableColumn("pick", field="pk", title="", orderable=False, searchable=False),
        DataTableColumn("brand_name", title="Brand"),
        DataTableColumn("strength", title="Strength", searchable=False),
        DataTableColumn("form_as_registered", title="Form", searchable=False),
        DataTableColumn("generic_name", title="Generic", searchable=False),
        DataTableColumn("manufacturer", title="Maker", searchable=False),
        DataTableColumn("unit_price", title="MRP", searchable=False),
        DataTableColumn(
            "ours",
            title="In our list",
            orderable=False,
            searchable=False,
            render=lambda o, view: o.pk in view.ours,
        ),
    ]

    @cached_property
    def ours(self):
        return catalog.adopted_ids()

    def get_base_queryset(self):
        return CatalogMedicine.objects.filter(is_active=True)

    def filter_queryset(self, queryset):
        if self.request.GET.get("form"):
            queryset = queryset.filter(dose_form=self.request.GET["form"])
        if self.request.GET.get("missing") == "1":
            queryset = queryset.exclude(pk__in=self.ours)
        return queryset

    def _apply_global_search(self, queryset, columns):
        # Every word anywhere: "napa 500", "beximco paracetamol", a DAR number.
        return catalog.search(queryset, self._search_value())


class CatalogAdoptView(DashboardPermissionMixin, View):
    permission_required = "masters.add_medicine"

    def post(self, request):
        wanted = [int(pk) for pk in request.POST.getlist("pick") if pk.isdigit()][:MOST_AT_ONCE]
        entries = list(CatalogMedicine.objects.filter(pk__in=wanted, is_active=True))
        if not entries:
            messages.error(request, _("Tick the medicines to add first."))
            return redirect("pharmacy:catalog")
        added, had = catalog.adopt(entries)
        if added:
            said = ngettext(
                "%(count)s medicine added to your list.", "%(count)s medicines added to your list.", added
            )
            messages.success(request, said % {"count": added})
        if had:
            said = ngettext(
                "%(count)s was in your list already.", "%(count)s were in your list already.", had
            )
            messages.info(request, said % {"count": had})
        return redirect("pharmacy:catalog")


# --------------------------------------------------------------------- labels


class LabelsView(PharmacySection, View):
    """Choose what to print labels for."""

    permission_required = "masters.view_medicine"
    page_title = _("Barcode labels")
    active_menu = "pharmacy_labels"

    def get(self, request):
        return self.page("pharmacy/labels.html", {"most": MOST_LABELS})


class LabelsPrintView(DashboardPermissionMixin, TemplateView):
    """A sheet of shelf or pack labels: name, price, rack and a code the counter can scan."""

    template_name = "pharmacy/print/labels.html"
    permission_required = "masters.view_medicine"

    def get_context_data(self, **kwargs):
        ids = [int(pk) for pk in self.request.GET.getlist("medicine") if pk.isdigit()]
        copies = [_whole(value) for value in self.request.GET.getlist("copies")]
        medicines = {m.pk: m for m in Medicine.objects.filter(Q(pk__in=ids))}
        # The rack in the store this person works in, as the pharmacy screens chose it.
        racks = dict(
            ShelfRule.objects.filter(store_id=self.request.session.get("pharmacy_store"), medicine_id__in=ids)
            .exclude(rack="")
            .values_list("medicine_id", "rack")
        )
        labels = []
        for index, pk in enumerate(ids):
            medicine = medicines.get(pk)
            if medicine is None:
                continue
            count = copies[index] if index < len(copies) and copies[index] else 1
            labels += [_label(medicine, racks.get(pk, ""))] * count
        return {
            **super().get_context_data(**kwargs),
            "labels": labels[:MOST_LABELS],
            "page_title": _("Barcode labels"),
        }


def _whole(value):
    try:
        return max(0, min(int(value), MOST_LABELS))
    except (TypeError, ValueError):
        return 0


def _label(medicine, rack=""):
    code = medicine.scan_code
    return {
        "title": medicine.label,
        "note": medicine.generic_name,
        "price": medicine.mrp,
        "rack": rack,
        "code": code,
        "bars": barcode.bars(code),
    }
