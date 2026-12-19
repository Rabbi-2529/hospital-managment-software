"""What this phase adds to a patient's 360-degree timeline.

Registered from here so `apps.patients` never has to import `apps.emr`: the whole
reason Phase 7 built a registry instead of a hard-coded list.
"""

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.patients.timeline import TimelineEvent, register_source

from .models import Certificate, Consultation, Vitals


def _consultations(patient, limit=40):
    rows = (
        Consultation.objects.alive().signed().filter(patient=patient).select_related("doctor__user")[:limit]
    )
    for consultation in rows:
        yield TimelineEvent(
            when=consultation.seen_at,
            title=str(_("Seen by %(doctor)s")) % {"doctor": consultation.doctor.display_name},
            kind="consultation",
            detail=consultation.summary_line,
            url=reverse("emr:detail", args=[consultation.pk]),
            icon="stethoscope",
            badge=consultation.get_kind_display(),
        )


def _vitals(patient, limit=40):
    for reading in Vitals.objects.filter(patient=patient)[:limit]:
        bits = []
        if reading.blood_pressure:
            bits.append(f"BP {reading.blood_pressure}")
        if reading.pulse:
            bits.append(f"pulse {reading.pulse}")
        if reading.temperature:
            bits.append(f"temp {reading.temperature}")
        if reading.spo2:
            bits.append(f"SpO2 {reading.spo2}%")
        if reading.weight_kg:
            bits.append(f"{reading.weight_kg} kg")
        if not bits:
            continue
        yield TimelineEvent(
            when=reading.taken_at,
            title=str(_("Vitals")),
            kind="vitals",
            detail=", ".join(bits),
            icon="activity",
            badge=str(_("concerning")) if reading.is_concerning else "",
        )


def _certificates(patient, limit=20):
    for certificate in Certificate.objects.filter(patient=patient)[:limit]:
        yield TimelineEvent(
            when=certificate.issued_on,
            title=certificate.get_kind_display(),
            kind="certificate",
            detail=certificate.diagnosis_text,
            url=reverse("emr:certificate_print", args=[certificate.pk]),
            icon="file-text",
        )


register_source("consultation", _("Consultations"), _consultations, permission="emr.view_consultation")
register_source("vitals", _("Vitals"), _vitals, permission="emr.view_vitals")
register_source("certificate", _("Certificates"), _certificates, permission="emr.view_certificate")
