"""Trips in the search box."""

from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from apps.core.search import register_search

from .models import Trip


def _trips(term, request):
    rows = Trip.objects.filter(
        Q(number__icontains=term)
        | Q(caller__icontains=term)
        | Q(caller_phone__icontains=term)
        | Q(patient__full_name__icontains=term)
    )
    for trip in rows.select_related("patient")[:5]:
        yield {
            "title": f"{trip.number} -- {trip.patient.full_name if trip.patient else trip.caller}",
            "subtitle": f"{trip.from_place} / {trip.to_place}",
            "url": trip.get_absolute_url(),
        }


register_search(
    "ambulance_trips",
    label=_("Ambulance trips"),
    search=_trips,
    icon="pulse",
    permission="ambulance.view_trip",
)
