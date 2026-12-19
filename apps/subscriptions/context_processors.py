"""Subscription state for the dashboard shell: the banner, mostly."""

from .states import AccessState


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

    return {
        "subscription_state": state,
        "subscription_label": tenant.access_label,
        "subscription_banner": banner,
        "subscription_days_left": tenant.days_remaining,
    }
