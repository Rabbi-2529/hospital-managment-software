"""Consultations in the command palette."""

from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.search import register_search

from .models import Consultation


def _search_consultations(term, request):
    from django.db.models import Q

    queryset = (
        Consultation.objects.alive()
        .filter(
            Q(patient__full_name__icontains=term)
            | Q(patient__mrn__icontains=term)
            | Q(number__icontains=term)
        )
        .select_related("patient", "doctor__user")
    )
    for consultation in queryset[:5]:
        yield {
            "title": f"{consultation.patient.full_name} -- {timezone.localtime(consultation.seen_at):%d %b %Y}",
            "subtitle": f"{consultation.doctor.display_name} / {consultation.get_status_display()}",
            "url": reverse("emr:detail", args=[consultation.pk]),
        }


register_search(
    "consultations",
    label=_("Consultations"),
    search=_search_consultations,
    icon="file-text",
    permission="emr.view_consultation",
)
