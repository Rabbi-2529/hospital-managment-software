"""Today's appointments in the command palette."""

from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.search import register_search

from .models import Appointment


def _search_appointments(term, request):
    from django.db.models import Q

    queryset = Appointment.objects.filter(
        Q(patient__full_name__icontains=term) | Q(patient__mrn__icontains=term)
    ).select_related("patient", "doctor__user")
    for appointment in queryset.order_by("-start_at")[:5]:
        local = timezone.localtime(appointment.start_at)
        yield {
            "title": f"{appointment.patient.full_name} -- {local:%d %b %H:%M}",
            "subtitle": f"{appointment.doctor.display_name} / {appointment.get_status_display()}",
            "url": reverse("appointments:detail", args=[appointment.pk]),
        }


register_search(
    "appointments",
    label=_("Appointments"),
    search=_search_appointments,
    icon="calendar",
    permission="appointments.view_appointment",
)
