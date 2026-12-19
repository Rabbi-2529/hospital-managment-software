"""Ambulance trips on the patient's timeline."""

from django.utils.translation import gettext_lazy as _

from apps.patients.timeline import TimelineEvent, register_source

from .models import Trip


def _trips(patient, limit=40):
    for trip in Trip.objects.done().filter(patient=patient)[:limit]:
        yield TimelineEvent(
            when=trip.sent_at,
            title=str(_("By ambulance")),
            kind="ambulance",
            detail=f"{trip.from_place} / {trip.to_place}",
            url=trip.get_absolute_url(),
            icon="pulse",
        )


register_source("ambulance", _("Ambulance"), _trips, permission="ambulance.view_trip")
