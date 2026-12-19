"""Sales, stock cards and the medicine picker."""

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.search import register_search
from apps.core.select2 import register_select2
from apps.masters.models import Medicine

from .models import Batch, Sale


def _search_sales(term, request):
    rows = Sale.objects.filter(
        Q(number__icontains=term) | Q(patient__full_name__icontains=term) | Q(customer_name__icontains=term)
    ).select_related("patient")
    for sale in rows[:5]:
        yield {
            "title": f"{sale.number} -- {sale.buyer}",
            "subtitle": f"{sale.total} / {timezone.localtime(sale.sold_at):%d %b %Y}",
            "url": reverse("pharmacy:sale", args=[sale.pk]),
        }


def _search_stock(term, request):
    rows = Medicine.objects.active().filter(
        Q(brand_name__icontains=term) | Q(generic_name__icontains=term) | Q(barcode=term)
    )
    for medicine in rows[:5]:
        yield {
            "title": medicine.label,
            "subtitle": medicine.generic_name,
            "url": reverse("pharmacy:card", args=[medicine.pk]),
        }


register_search(
    "pharmacy_sales",
    label=_("Pharmacy sales"),
    search=_search_sales,
    icon="card",
    permission="pharmacy.view_sale",
)
register_search(
    "stock",
    label=_("Medicines in stock"),
    search=_search_stock,
    icon="list",
    permission="pharmacy.view_stocklevel",
)


def _usual_terms(medicine):
    """What it was last bought and sold at, to fill the rest of the line in."""
    last = Batch.objects.filter(medicine=medicine).select_related("received_as").order_by("-pk").first()
    terms = {"pack_size": medicine.units_per_pack}
    if last is not None:
        terms["sale_price"] = str(last.sale_price)
        received = getattr(last, "received_as", None)
        if received is not None:
            terms["pack_size"] = received.pack_size
            terms["pack_cost"] = str(received.pack_cost)
    return terms


register_select2(
    "stocked_medicine",
    model=Medicine,
    search_fields=["brand_name", "generic_name", "code", "barcode"],
    label=lambda m: m.full_label,
    subtitle=lambda m: " / ".join(filter(None, [m.get_dose_form_display(), m.manufacturer])),
    extra=_usual_terms,
    permission="pharmacy.view_stocklevel",
    min_length=2,
    order_by=("brand_name",),
)
