"""Subscription state for the dashboard shell: the banner, mostly."""

from django.utils.translation import gettext as _

from apps.licensing import state as licensing

from .states import AccessState


def licence_banner():
    """The copy's licence, when it needs saying; it outranks the subscription's own banner."""
    current = licensing.status()
    if current.state in (licensing.MISSING, licensing.INVALID, licensing.EXPIRED):
        return {
            "level": "danger",
            "text": _(
                "This copy of the system has no licence in force, so records are read-only. "
                "Ask whoever runs the server to install a licence key."
            ),
        }
    if current.state == licensing.GRACE:
        return {
            "level": "warning",
            "text": _(
                "The licence has expired. Everything keeps working until %(date)s; renew it before then."
            )
            % {"date": current.grace_ends.strftime("%d %b %Y")},
        }
    if current.state == licensing.ENDING:
        return {
            "level": "info",
            "text": _("The licence ends on %(date)s.")
            % {"date": current.licence.expires.strftime("%d %b %Y")},
        }
    return None


def subscription(request):
    tenant = getattr(request, "tenant", None)
    if tenant is None:
        return {"subscription_state": None}

    state = tenant.access_state
    banner = None
    if state == AccessState.GRACE:
        banner = {
            "level": "warning",
            "text": "Payment is overdue. The hospital stays fully usable until %s."
            % (tenant.grace_ends_on.strftime("%d %b %Y") if tenant.grace_ends_on else ""),
        }
    elif state == AccessState.EXPIRED:
        banner = {"level": "danger", "text": "The subscription has expired. Records are read-only."}
    elif state == AccessState.TRIAL:
        left = tenant.days_remaining
        if left is not None and left <= 7:
            banner = {
                "level": "info",
                "text": "Trial ends in {} day{}.".format(left, "" if left == 1 else "s"),
            }

    banner = licence_banner() or banner
    return {
        "subscription_state": state,
        "subscription_label": tenant.access_label,
        "subscription_banner": banner,
        "subscription_days_left": tenant.days_remaining,
    }
