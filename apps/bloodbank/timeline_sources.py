"""Blood given, on the patient's timeline."""

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.patients.timeline import TimelineEvent, register_source

from .models import BloodIssue


def _issues(patient, limit=40):
    rows = BloodIssue.objects.standing().filter(request__patient=patient)
    for row in rows.select_related("unit__component")[:limit]:
        yield TimelineEvent(
            when=row.issued_at,
            title=str(_("Blood issued")),
            kind="blood",
            detail=". ".join(filter(None, [str(row.unit), row.reaction])),
            url=reverse("bloodbank:issue", args=[row.pk]),
            icon="heart",
            badge="badge-danger" if row.reaction_at else "",
        )


register_source("blood", _("Blood"), _issues, permission="bloodbank.view_bloodissue")
