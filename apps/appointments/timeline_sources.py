"""What Phase 9 adds to the patient's 360 timeline.

The registry Phase 7 built exists exactly for this: appointments appear on the patient
record without `apps/patients` learning that appointments exist.
"""

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.patients.timeline import TimelineEvent, register_source

from .models import Appointment, AppointmentStatus


def _appointments(patient, limit):
    queryset = (
        Appointment.objects.filter(patient=patient)
        .select_related("doctor__user", "branch")
        .order_by("-start_at")[:limit]
    )
    for appointment in queryset:
        yield TimelineEvent(
            when=appointment.start_at,
            title=_("%(kind)s with %(doctor)s")
            % {"kind": appointment.get_visit_kind_display(), "doctor": appointment.doctor.display_name},
            kind="appointment",
            detail=appointment.reason or appointment.branch.name,
            url=reverse("appointments:detail", kwargs={"pk": appointment.pk}),
            icon="calendar",
            badge="badge-danger" if appointment.status == AppointmentStatus.NO_SHOW else "",
            meta={"status": appointment.get_status_display()},
        )


register_source(
    "appointment",
    _("Appointments"),
    _appointments,
    permission="appointments.view_appointment",
    icon="calendar",
)
