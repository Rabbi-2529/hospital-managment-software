"""Imaging on the patient timeline. The wording only once it is signed."""

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.patients.timeline import TimelineEvent, register_source

from .models import ImagingStudy, StudyStatus


def _studies(patient, limit=40):
    rows = (
        ImagingStudy.objects.filter(patient=patient)
        .exclude(status=StudyStatus.CANCELLED)
        .select_related("procedure", "report")[:limit]
    )
    for study in rows:
        signed = study.is_reported
        yield TimelineEvent(
            when=study.reported_at or study.performed_at or study.ordered_at,
            title=study.procedure.name,
            kind="imaging",
            detail=study.report.impression[:160] if signed else str(study.get_status_display()),
            url=reverse("radiology:report" if signed else "radiology:detail", args=[study.pk]),
            icon="image",
            badge="badge-danger" if signed and study.has_critical else "",
        )


register_source("imaging", _("Imaging"), _studies, permission="radiology.view_imagingstudy")
