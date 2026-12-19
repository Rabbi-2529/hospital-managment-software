"""What Phase 7 itself contributes to the timeline.

Registration, documents, recorded conditions and the merge history. Later phases add
visits, admissions, results, prescriptions and bills the same way, from their own
apps, without touching this file.
"""

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from .timeline import TimelineEvent, register_source


def _registration(patient, limit):
    yield TimelineEvent(
        when=patient.registered_on,
        title=_("Registered"),
        kind="registration",
        detail=_("%(mrn)s at %(branch)s") % {"mrn": patient.mrn, "branch": patient.branch.name},
        icon="user",
    )
    if patient.is_deceased and patient.died_on:
        yield TimelineEvent(
            when=patient.died_on,
            title=_("Recorded as deceased"),
            kind="death",
            icon="alert",
            badge="badge-danger",
        )


def _documents(patient, limit):
    for document in patient.documents.all()[:limit]:
        yield TimelineEvent(
            when=document.document_date or document.created_at,
            title=document.title,
            kind="document",
            detail=document.get_kind_display(),
            url=document.file.url if document.file else "",
            icon="file",
        )


def _conditions(patient, limit):
    for condition in patient.conditions.all()[:limit]:
        if not condition.since:
            continue
        yield TimelineEvent(
            when=condition.since,
            title=condition.name,
            kind="condition",
            detail=str(condition.diagnosis) if condition.diagnosis_id else condition.notes,
            icon="heart",
        )


def _merges(patient, limit):
    for merge in patient.merges_won.all()[:limit]:
        yield TimelineEvent(
            when=merge.created_at,
            title=_("Merged with %(mrn)s") % {"mrn": merge.merged_mrn},
            kind="merge",
            detail=merge.reason,
            icon="merge",
            badge="badge-muted",
        )


def _allergies(patient, limit):
    for allergy in patient.allergies.all()[:limit]:
        yield TimelineEvent(
            when=allergy.noted_on,
            title=_("Allergy: %(substance)s") % {"substance": allergy.substance},
            kind="allergy",
            detail=allergy.reaction or allergy.get_severity_display(),
            icon="alert",
            badge="badge-danger" if allergy.is_critical else "",
        )


def register_all():
    register_source("registration", _("Registration"), _registration, icon="user")
    register_source(
        "allergy", _("Allergies"), _allergies, permission="patients.view_patientallergy", icon="alert"
    )
    register_source(
        "condition", _("Conditions"), _conditions, permission="patients.view_chroniccondition", icon="heart"
    )
    register_source(
        "document", _("Documents"), _documents, permission="patients.view_patientdocument", icon="file"
    )
    register_source(
        "merge", _("Record merges"), _merges, permission="patients.view_patientmerge", icon="merge"
    )


register_all()


def patient_url(patient):
    return reverse("patients:detail", kwargs={"pk": patient.pk})
