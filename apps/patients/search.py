"""Patients in the command palette (Ctrl K)."""

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.core.search import register_search

from .models import Patient


def _search_patients(term, request):
    for patient in Patient.objects.active().search(term)[:5]:
        yield {
            "title": f"{patient.full_name} ({patient.mrn})",
            "subtitle": f"{patient.get_gender_display()} / {patient.age_display}",
            "url": reverse("patients:detail", kwargs={"pk": patient.pk}),
        }


register_search(
    "patients",
    label=_("Patients"),
    search=_search_patients,
    icon="user",
    permission="patients.view_patient",
)
