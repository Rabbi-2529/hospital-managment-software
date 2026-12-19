"""Lab results on the patient timeline.

Only released ones. An entered-but-unverified result appearing in a patient's
history would be exactly the failure the verification step exists to prevent.
"""

from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.patients.timeline import TimelineEvent, register_source

from .models import LabOrder


def _lab_orders(patient, limit=40):
    rows = (
        LabOrder.objects.filter(patient=patient)
        .select_related("doctor__user")
        .prefetch_related("items__test", "results")[:limit]
    )
    for order in rows:
        tests = ", ".join(str(item.test) for item in order.items.all()[:4])
        # "Critical" beside an unreleased order is the result, leaked in one word.
        abnormal = [r for r in order.results.all() if r.flag] if order.is_released else []
        badge = ""
        if order.is_released and order.has_critical:
            badge = str(_("critical"))
        elif abnormal:
            badge = str(_("%(n)s abnormal")) % {"n": len(abnormal)}
        yield TimelineEvent(
            when=order.released_at or order.ordered_at,
            title=str(_("Laboratory")) if order.is_released else str(_("Lab order")),
            kind="lab",
            detail=tests,
            url=(
                reverse("lab:report", args=[order.pk])
                if order.is_released
                else reverse("lab:order_detail", args=[order.pk])
            ),
            icon="flask",
            badge=badge or order.get_status_display(),
        )


register_source("lab", _("Laboratory"), _lab_orders, permission="lab.view_laborder")
