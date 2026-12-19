"""Doctors in the command palette."""

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.core.search import register_search

from .models import Doctor


def _search_doctors(term, request):
    from django.db.models import Q

    queryset = (
        Doctor.objects.usable()
        .filter(
            Q(user__full_name__icontains=term)
            | Q(code__icontains=term)
            | Q(specialities__name__icontains=term)
        )
        .distinct()
    )
    for doctor in queryset[:5]:
        yield {
            "title": doctor.display_name,
            "subtitle": doctor.speciality_names or doctor.qualifications,
            "url": reverse("staff:doctor_detail", args=[doctor.pk]),
        }


register_search(
    "doctors", label=_("Doctors"), search=_search_doctors, icon="user", permission="staff.view_doctor"
)
