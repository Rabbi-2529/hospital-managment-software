"""Stays in hospital on the patient timeline: one line coming in, one going out."""

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.patients.timeline import TimelineEvent, register_source

from .models import Admission, AdmissionStatus, Outcome


def _admissions(patient, limit=40):
    rows = (
        Admission.objects.filter(patient=patient)
        .exclude(status=AdmissionStatus.CANCELLED)
        .select_related("consultant__user")[:limit]
    )
    for admission in rows:
        url = reverse("ipd:detail", args=[admission.pk])
        yield TimelineEvent(
            when=admission.admitted_at,
            title=str(_("Admitted")),
            kind="admission",
            detail=f"{admission.number}, {admission.consultant.display_name}. {admission.reason}"[:200],
            url=url,
            icon="bed",
        )
        if admission.discharged_at:
            yield TimelineEvent(
                when=admission.discharged_at,
                title=str(_("Left hospital")),
                kind="admission",
                detail=f"{admission.number}: {admission.get_outcome_display()}",
                url=url,
                icon="bed",
                badge="badge-danger" if admission.outcome in (Outcome.DIED, Outcome.LAMA) else "",
            )


register_source("admissions", _("Inpatient stays"), _admissions, permission="ipd.view_admission")
