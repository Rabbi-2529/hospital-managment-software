"""Lab orders in the command palette, by number, patient or barcode."""

from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.search import register_search

from .models import LabOrder


def _search_orders(term, request):
    from django.db.models import Q

    queryset = (
        LabOrder.objects.filter(
            Q(number__icontains=term)
            | Q(patient__full_name__icontains=term)
            | Q(patient__mrn__icontains=term)
            | Q(samples__barcode__icontains=term)
        )
        .select_related("patient")
        .distinct()
    )
    for order in queryset.order_by("-ordered_at")[:5]:
        yield {
            "title": f"{order.number or order.pk} -- {order.patient.full_name}",
            "subtitle": f"{order.get_status_display()} / {timezone.localtime(order.ordered_at):%d %b}",
            "url": reverse("lab:order_detail", args=[order.pk]),
        }


register_search(
    "lab",
    label=_("Lab orders"),
    search=_search_orders,
    icon="flask",
    permission="lab.view_laborder",
)
