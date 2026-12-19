"""Admissions in the command palette, by number or patient."""

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.search import register_search

from .models import Admission


def _search_admissions(term, request):
    rows = Admission.objects.filter(
        Q(number__icontains=term) | Q(patient__full_name__icontains=term) | Q(patient__mrn__icontains=term)
    ).select_related("patient")
    for admission in rows.order_by("-admitted_at")[:5]:
        yield {
            "title": f"{admission.number} -- {admission.patient.full_name}",
            "subtitle": f"{admission.get_status_display()} / {timezone.localtime(admission.admitted_at):%d %b %Y}",
            "url": reverse("ipd:detail", args=[admission.pk]),
        }


register_search(
    "admissions",
    label=_("Inpatients"),
    search=_search_admissions,
    icon="bed",
    permission="ipd.view_admission",
)
