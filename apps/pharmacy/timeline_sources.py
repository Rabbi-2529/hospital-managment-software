"""What the pharmacy gave somebody, on their timeline."""

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.patients.timeline import TimelineEvent, register_source

from .models import Sale


def _sales(patient, limit=40):
    rows = Sale.objects.filter(patient=patient).prefetch_related("lines__medicine")[:limit]
    for sale in rows:
        yield TimelineEvent(
            when=sale.sold_at,
            title=str(_("Medicines from the pharmacy")),
            kind="pharmacy",
            detail=", ".join(str(line) for line in sale.lines.all())[:200],
            url=reverse("pharmacy:sale", args=[sale.pk]),
            icon="card",
        )


register_source("pharmacy", _("Pharmacy"), _sales, permission="pharmacy.view_sale")
