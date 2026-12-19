"""Imaging studies in the command palette, by number or patient."""

from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.core.search import register_search

from .models import ImagingStudy


def _search_studies(term, request):
    rows = ImagingStudy.objects.filter(
        Q(number__icontains=term) | Q(patient__full_name__icontains=term) | Q(patient__mrn__icontains=term)
    ).select_related("patient", "procedure")
    for study in rows.order_by("-ordered_at")[:5]:
        yield {
            "title": f"{study.number} -- {study.patient.full_name}",
            "subtitle": f"{study.procedure.name} / {study.get_status_display()}",
            "url": reverse("radiology:detail", args=[study.pk]),
        }


register_search(
    "radiology",
    label=_("Imaging"),
    search=_search_studies,
    icon="image",
    permission="radiology.view_imagingstudy",
)
