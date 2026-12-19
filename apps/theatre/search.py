"""Operations in the command palette, and the picker for what theatre uses."""

from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.core.search import register_search
from apps.core.select2 import register_select2
from apps.masters.models import Medicine

from .models import Surgery


def _search(term, request):
    rows = Surgery.objects.filter(
        Q(number__icontains=term) | Q(patient__full_name__icontains=term) | Q(patient__mrn__icontains=term)
    ).select_related("patient", "procedure")
    for surgery in rows[:5]:
        yield {
            "title": f"{surgery.number} -- {surgery.patient.full_name}",
            "subtitle": f"{surgery.title} / {surgery.get_status_display()}",
            "url": reverse("theatre:detail", args=[surgery.pk]),
        }


register_search(
    "surgeries", label=_("Operations"), search=_search, icon="list", permission="theatre.view_surgery"
)
register_select2(
    "theatre_item",
    model=Medicine,
    search_fields=["brand_name", "generic_name", "code", "barcode"],
    label=lambda m: m.full_label,
    subtitle=lambda m: " / ".join(filter(None, [m.get_dose_form_display(), m.manufacturer])),
    permission="theatre.run_surgery",
    min_length=2,
    order_by=("brand_name",),
)
