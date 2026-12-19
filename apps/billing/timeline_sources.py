"""Bills on a patient's timeline, for people allowed to see bills."""

from django.utils.translation import gettext_lazy as _

from apps.patients.timeline import TimelineEvent, register_source

from .models import Bill


def _bills(patient, limit=40):
    for bill in Bill.objects.issued().filter(patient=patient).order_by("-issued_at")[:limit]:
        yield TimelineEvent(
            when=bill.issued_at,
            title=str(_("Bill %(number)s") % {"number": bill.number}),
            kind="billing",
            detail=f"{bill.net}, {bill.state['label']}",
            url=bill.get_absolute_url(),
            icon="card",
        )


register_source("billing", _("Billing"), _bills, permission="billing.view_bill")
