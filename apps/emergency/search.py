"""Emergency visits in the command palette."""

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.search import register_search

from .models import EmergencyVisit


def _search(term, request):
    rows = EmergencyVisit.objects.filter(
        Q(number__icontains=term) | Q(patient__full_name__icontains=term) | Q(patient__mrn__icontains=term)
    ).select_related("patient")
    for visit in rows[:5]:
        yield {
            "title": f"{visit.number} -- {visit.patient.full_name}",
            "subtitle": f"{visit.complaint} / {timezone.localtime(visit.arrived_at):%d %b %Y}",
            "url": reverse("emergency:detail", args=[visit.pk]),
        }


register_search(
    "emergency",
    label=_("Emergency"),
    search=_search,
    icon="list",
    permission="emergency.view_emergencyvisit",
)
