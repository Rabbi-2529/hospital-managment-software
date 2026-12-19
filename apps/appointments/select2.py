"""Appointment picker, for the phases that bill and prescribe against a visit."""

from django.utils import timezone

from apps.core.select2 import register_select2

from .models import Appointment


def _label(appointment):
    local = timezone.localtime(appointment.start_at)
    return f"{appointment.patient.full_name} -- {local:%d %b %H:%M}"


register_select2(
    "appointment",
    model=Appointment,
    search_fields=["patient__full_name", "patient__mrn", "doctor__user__full_name"],
    label=_label,
    subtitle=lambda a: f"{a.doctor.display_name} / {a.get_status_display()}",
    permission="appointments.view_appointment",
    min_length=2,
    order_by=("-start_at",),
)
