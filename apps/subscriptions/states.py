"""What a hospital is allowed to do today, and why.

Deliberately free of model imports: `apps.tenants` imports this, and
`apps.subscriptions.models` imports `apps.tenants`, so anything heavier here would be a
circular import.

The state is **derived**, never stored. A stored status drifts the moment a date passes
with nobody logged in; a derived one is always right. The cost is that it must be
computed in two places -- in Python for one hospital, in SQL for a list of them -- so
`tests/test_subscriptions.py` asserts the two agree across a matrix of dates.
"""

from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class Lifecycle(models.TextChoices):
    """What the platform team set by hand. Dates decide the rest."""

    PENDING = "pending", _("Awaiting activation")
    ACTIVE = "active", _("Active")
    SUSPENDED = "suspended", _("Suspended")
    CANCELLED = "cancelled", _("Cancelled")


class AccessState(models.TextChoices):
    """What the hospital actually gets right now."""

    TRIAL = "trial", _("Trial")
    ACTIVE = "active", _("Active")
    GRACE = "grace", _("Payment overdue")
    EXPIRED = "expired", _("Expired")
    SUSPENDED = "suspended", _("Suspended")
    PENDING = "pending", _("Awaiting activation")


#: States that may use the hospital normally.
WORKING_STATES = {AccessState.TRIAL, AccessState.ACTIVE, AccessState.GRACE}

#: States that may read but not write. Losing access to your own records because an
#: invoice is late would be indefensible in a hospital, so grace is read-write and only
#: expiry drops to read-only.
READ_ONLY_STATES = {AccessState.EXPIRED}

#: States locked out of the hospital entirely, apart from the billing screen.
LOCKED_STATES = {AccessState.SUSPENDED, AccessState.PENDING}

BADGE_CLASS = {
    AccessState.TRIAL: "badge-info",
    AccessState.ACTIVE: "badge-success",
    AccessState.GRACE: "badge-warning",
    AccessState.EXPIRED: "badge-danger",
    AccessState.SUSPENDED: "badge-danger",
    AccessState.PENDING: "badge-muted",
}


def grace_days():
    return int(getattr(settings, "SUBSCRIPTION_GRACE_DAYS", 7))


def compute_access_state(*, lifecycle, trial_ends_at, paid_until, today=None):
    """The single definition of the rule, in Python.

    `annotate_access_state` below mirrors this in SQL; the two are tested against each
    other. Change one and you must change both.
    """
    today = today or timezone.localdate()

    if lifecycle == Lifecycle.SUSPENDED:
        return AccessState.SUSPENDED
    if lifecycle == Lifecycle.PENDING:
        return AccessState.PENDING
    if lifecycle == Lifecycle.CANCELLED:
        return AccessState.EXPIRED

    if paid_until and paid_until >= today:
        return AccessState.ACTIVE
    if trial_ends_at and trial_ends_at >= today and not paid_until:
        return AccessState.TRIAL

    # Both windows are behind us. The later of the two starts the grace clock.
    ended = max([d for d in (paid_until, trial_ends_at) if d], default=None)
    if ended is None:
        # Never given a trial or a paid period. "Expired" would be a lie, and worse, it
        # would leave a hospital nobody has activated readable rather than locked.
        return AccessState.PENDING
    if today <= ended + timedelta(days=grace_days()):
        return AccessState.GRACE
    return AccessState.EXPIRED


def annotate_access_state(queryset, today=None):
    """The same rule as SQL, so a 500-hospital list is one query, not 500.

    Kept beside `compute_access_state` on purpose: they are one rule in two dialects.
    """
    from django.db.models import Case, Q, Value, When
    from django.db.models.functions import Coalesce, Greatest

    today = today or timezone.localdate()
    grace_cutoff = today - timedelta(days=grace_days())

    # Greatest() returns NULL if either argument is NULL on most backends, so coalesce
    # each date to a far-past sentinel first.
    floor = today - timedelta(days=365 * 100)

    return queryset.annotate(
        _ended=Greatest(
            Coalesce("paid_until", Value(floor)),
            Coalesce("trial_ends_at", Value(floor)),
        ),
        access_state_sql=Case(
            When(lifecycle=Lifecycle.SUSPENDED, then=Value(AccessState.SUSPENDED)),
            When(lifecycle=Lifecycle.PENDING, then=Value(AccessState.PENDING)),
            When(lifecycle=Lifecycle.CANCELLED, then=Value(AccessState.EXPIRED)),
            When(paid_until__gte=today, then=Value(AccessState.ACTIVE)),
            When(
                Q(trial_ends_at__gte=today) & Q(paid_until__isnull=True),
                then=Value(AccessState.TRIAL),
            ),
            When(
                Q(paid_until__isnull=True) & Q(trial_ends_at__isnull=True),
                then=Value(AccessState.PENDING),
            ),
            When(_ended__gte=grace_cutoff, then=Value(AccessState.GRACE)),
            default=Value(AccessState.EXPIRED),
            output_field=models.CharField(),
        ),
    )
