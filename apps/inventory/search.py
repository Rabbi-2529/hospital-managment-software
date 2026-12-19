"""Items and assets in the search box, and the item picker."""

from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.core.search import register_search
from apps.core.select2 import register_select2

from .models import Asset, Item, Requisition


def _items(term, request):
    rows = (
        Item.objects.active()
        .filter(Q(name__icontains=term) | Q(code__icontains=term) | Q(barcode=term))
        .select_related("category")
    )
    for item in rows[:5]:
        yield {
            "title": item.name,
            "subtitle": f"{item.code} / {item.category}",
            "url": reverse("inventory:card", args=[item.pk]),
        }


def _assets(term, request):
    rows = Asset.objects.filter(
        Q(number__icontains=term) | Q(name__icontains=term) | Q(serial_no__icontains=term)
    ).select_related("department")
    for asset in rows[:5]:
        yield {
            "title": f"{asset.number} -- {asset.name}",
            "subtitle": " / ".join(filter(None, [str(asset.department or ""), asset.place])),
            "url": asset.get_absolute_url(),
        }


def _requisitions(term, request):
    rows = Requisition.objects.filter(
        Q(number__icontains=term) | Q(department__name__icontains=term)
    ).select_related("department")
    for row in rows[:5]:
        yield {
            "title": f"{row.number} -- {row.department}",
            "subtitle": str(row.get_status_display()),
            "url": row.get_absolute_url(),
        }


register_search(
    "items", label=_("Store items"), search=_items, icon="list", permission="inventory.view_itemlevel"
)
register_search("assets", label=_("Assets"), search=_assets, icon="list", permission="inventory.view_asset")
register_search(
    "requisitions",
    label=_("Requisitions"),
    search=_requisitions,
    icon="list",
    permission="inventory.view_requisition",
)
register_select2(
    "store_item",
    model=Item,
    search_fields=["name", "code", "barcode"],
    label=lambda item: f"{item.name} ({item.code})",
    subtitle=lambda item: " / ".join(filter(None, [str(item.category), str(item.unit or "")])),
    permission="inventory.view_item",
    min_length=1,
    order_by=("name",),
)
