"""Operations on the patient's timeline."""

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.patients.timeline import TimelineEvent, register_source

from .models import Surgery


def _surgeries(patient, limit=40):
    rows = Surgery.objects.done().filter(patient=patient).select_related("procedure", "surgeon__user")
    for surgery in rows[:limit]:
        yield TimelineEvent(
            when=surgery.started_at,
            title=str(_("Operation: %(name)s") % {"name": surgery.title}),
            kind="surgery",
            detail=f"{surgery.number}, {surgery.surgeon.display_name}",
            url=reverse("theatre:detail", args=[surgery.pk]),
            icon="list",
        )


register_source("theatre", _("Operations"), _surgeries, permission="theatre.view_surgery")
