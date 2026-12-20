"""The tenancy spine, and the commercial state that hangs off it.

`Tenant` is deliberately the one model that knows whether a hospital may use the system
today. The state is derived from dates rather than stored, so it is never stale -- see
`apps.subscriptions.states` for the rule and why it exists in two dialects.
"""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TimeStampedModel
from apps.subscriptions.states import (
    BADGE_CLASS,
    LOCKED_STATES,
    READ_ONLY_STATES,
    WORKING_STATES,
    AccessState,
    Lifecycle,
    annotate_access_state,
    compute_access_state,
    grace_days,
)


class HospitalQuerySet(models.QuerySet):
    def with_access_state(self, today=None):
        """Adds `access_state_sql` so a list of hospitals costs one query."""
        return annotate_access_state(self, today=today)

    def live(self):
        return self.filter(lifecycle__in=[Lifecycle.ACTIVE, Lifecycle.PENDING])

    def paying(self):
        return self.filter(lifecycle=Lifecycle.ACTIVE, paid_until__gte=timezone.localdate())


class Tenant(TimeStampedModel):
    """One subscribing hospital or hospital group.

    Its branches, staff, patients and every clinical and financial record hang off this
    row through `TenantOwnedModel.tenant`.
    """

    name = models.CharField(_("hospital name"), max_length=150)
    slug = models.SlugField(
        _("slug"),
        unique=True,
        help_text=_("Used for the subdomain and the media folder. Cannot be changed safely once set."),
    )
    email = models.EmailField(_("contact email"), blank=True)
    phone = models.CharField(_("contact phone"), max_length=20, blank=True)
    address = models.TextField(_("address"), blank=True)

    # ------------------------------------------------------------- commercial state
    plan = models.ForeignKey(
        "subscriptions.Plan",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tenants",
        verbose_name=_("plan"),
    )
    lifecycle = models.CharField(
        _("lifecycle"), max_length=12, choices=Lifecycle.choices, default=Lifecycle.ACTIVE
    )
    trial_ends_at = models.DateField(_("trial ends"), null=True, blank=True)
    paid_until = models.DateField(_("paid until"), null=True, blank=True)
    suspended_reason = models.CharField(_("reason for suspension"), max_length=200, blank=True)
    suspended_at = models.DateTimeField(_("suspended at"), null=True, blank=True)

    #: Per-hospital overrides of the plan's modules: {"pharmacy": true, "lab": false}.
    #: Set by the platform console when a hospital negotiates an exception.
    feature_overrides = models.JSONField(_("feature overrides"), default=dict, blank=True)

    is_active = models.BooleanField(
        _("active"),
        default=True,
        help_text=_("Legacy switch from Phase 0. `lifecycle` is now the real control."),
    )

    objects = HospitalQuerySet.as_manager()

    class Meta:
        ordering = ["name"]
        verbose_name = _("hospital")
        verbose_name_plural = _("hospitals")

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.lifecycle == Lifecycle.SUSPENDED and not self.suspended_reason:
            raise ValidationError({"suspended_reason": _("Say why, so support can answer the hospital.")})

    @property
    def media_prefix(self):
        """Where this hospital's uploads live, relative to MEDIA_ROOT."""
        from django.conf import settings

        return f"{settings.TENANT_MEDIA_PREFIX}/{self.slug}"

    # ------------------------------------------------------------------ access state
    @property
    def access_state(self):
        return compute_access_state(
            lifecycle=self.lifecycle,
            trial_ends_at=self.trial_ends_at,
            paid_until=self.paid_until,
        )

    @property
    def access_label(self):
        return AccessState(self.access_state).label

    @property
    def access_badge_class(self):
        return BADGE_CLASS.get(self.access_state, "badge-muted")

    @property
    def is_working(self):
        """Normal use: staff can read and write."""
        return self.access_state in WORKING_STATES

    @property
    def is_read_only(self):
        """Expired, or the copy's licence is not in force (apps/licensing/state.py)."""
        from apps.licensing.state import allows_writing

        return self.access_state in READ_ONLY_STATES or (not self.is_locked and not allows_writing())

    @property
    def is_locked(self):
        return self.access_state in LOCKED_STATES

    @property
    def access_ends_on(self):
        """The last day of the current window, whichever window that is."""
        dates = [d for d in (self.paid_until, self.trial_ends_at) if d]
        return max(dates) if dates else None

    @property
    def days_remaining(self):
        end = self.access_ends_on
        return (end - timezone.localdate()).days if end else None

    @property
    def grace_ends_on(self):
        end = self.access_ends_on
        return end + timedelta(days=grace_days()) if end else None

    # --------------------------------------------------------------- feature flags
    def can(self, module_key):
        """Is this module available to the hospital right now?

        Override first, then the plan. A hospital with no plan gets nothing, which is
        the safe default for a half-provisioned account.
        """
        from apps.licensing.state import allows_module

        if self.is_locked or not allows_module(module_key):
            return False
        override = (self.feature_overrides or {}).get(module_key)
        if override is not None:
            return bool(override)
        return bool(self.plan and self.plan.has_module(module_key))

    def includes(self, module_key):
        """Does this hospital see the module: its menu, its pages, its figures?

        Override first, then the plan, like `can()`. Unlike `can()`, a hospital with no plan
        sees everything: those are the ones set up by hand, before plans were sold, and
        taking their screens away would be a surprise. Nor is a locked hospital emptied
        out here: the lock has its own screen, and an expired one must still read.
        """
        from apps.licensing.state import allows_module

        if not allows_module(module_key):
            return False
        override = (self.feature_overrides or {}).get(module_key)
        if override is not None:
            return bool(override)
        return self.plan is None or self.plan.has_module(module_key)

    def enabled_modules(self):
        from apps.subscriptions.features import MODULE_KEYS

        return [key for key in MODULE_KEYS if self.can(key)]

    def limit(self, name):
        """A plan limit, or 0 (unlimited) when the hospital has no plan yet."""
        return self.plan.limits().get(name, 0) if self.plan else 0


class TenantDomain(TimeStampedModel):
    """A hostname that points at one hospital.

    Not tenant-owned, and that is forced by what it does: it is read to work out *which*
    hospital a request belongs to, before any tenant is active. A scoped manager would
    return nothing and every lookup would fail.

    It only ever decides **branding on anonymous pages**. Data scoping always comes from
    the signed-in user's own `tenant`, so a forged Host header cannot reach another
    hospital's records.
    """

    tenant = models.ForeignKey(
        "tenants.Tenant", on_delete=models.CASCADE, related_name="domains", verbose_name=_("hospital")
    )
    hostname = models.CharField(_("hostname"), max_length=253, unique=True)
    is_primary = models.BooleanField(_("primary"), default=False)
    is_verified = models.BooleanField(
        _("verified"), default=False, help_text=_("A custom domain is trusted only once DNS is confirmed.")
    )

    class Meta:
        ordering = ["hostname"]
        verbose_name = _("domain")
        verbose_name_plural = _("domains")

    def __str__(self):
        return self.hostname

    def save(self, *args, **kwargs):
        self.hostname = (self.hostname or "").strip().lower().rstrip(".")
        super().save(*args, **kwargs)
