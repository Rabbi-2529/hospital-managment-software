"""Emergency visits on the patient's timeline."""

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.patients.timeline import TimelineEvent, register_source

from .models import EmergencyVisit


def _visits(patient, limit=40):
    for visit in EmergencyVisit.objects.filter(patient=patient)[:limit]:
        yield TimelineEvent(
            when=visit.arrived_at,
            title=str(_("Came to emergency")),
            kind="emergency",
            detail=f"{visit.complaint}. {visit.get_disposition_display()}".strip(" ."),
            url=reverse("emergency:detail", args=[visit.pk]),
            icon="list",
        )


register_source("emergency", _("Emergency"), _visits, permission="emergency.view_emergencyvisit")
