"""Who may use the API, and who is told when something happens.

Nothing here keeps a key or a refresh token itself, only its digest: whoever reads the
database cannot use what is in it. A webhook's secret is the exception, because we have to
sign with it.
"""

import uuid

from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.crypto import EncryptedCharField
from apps.core.models import TenantManager, TenantOwnedModel, TenantQuerySet
from apps.core.numbered import user_key

from .events import EVENTS
from .scopes import SCOPES


class KeyQuerySet(TenantQuerySet):
    def live(self):
        today = timezone.localdate()
        return self.filter(revoked_at=None).filter(Q(expires_on=None) | Q(expires_on__gte=today))


class ApiKey(TenantOwnedModel):
    """Another system's way in. It is nobody's account: it may do what is ticked on it."""

    name = models.CharField(_("what it is for"), max_length=80)
    hint = models.CharField(_("ends in"), max_length=6, editable=False)
    digest = models.CharField(max_length=64, editable=False)
    scopes = models.JSONField(_("may"), default=list)
    expires_on = models.DateField(_("last day"), null=True, blank=True)
    created_by = user_key(verbose_name=_("made by"))
    last_used_at = models.DateTimeField(_("last used"), null=True, blank=True, editable=False)
    last_used_from = models.CharField(_("from"), max_length=45, blank=True, editable=False)
    revoked_at = models.DateTimeField(null=True, blank=True, editable=False)
    revoked_by = user_key(editable=False)

    objects = TenantManager.from_queryset(KeyQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("API key")
        constraints = [models.UniqueConstraint(fields=["tenant", "digest"], name="uniq_apikey_digest")]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("integrations:key", args=[self.pk])

    @property
    def has_ended(self):
        return bool(self.expires_on and self.expires_on < timezone.localdate())

    @property
    def state(self):
        return "revoked" if self.revoked_at else "ended" if self.has_ended else "live"

    def get_state_display(self):
        return {"revoked": _("Switched off"), "ended": _("Out of date"), "live": _("Working")}[self.state]

    @property
    def state_class(self):
        return {"revoked": "badge-muted", "ended": "badge-warning", "live": "badge-success"}[self.state]

    @property
    def scope_labels(self):
        return [SCOPES[name].label for name in SCOPES if name in self.scopes]


class ApiSession(TenantOwnedModel):
    """One member of staff signed in from one app, until they sign out or it runs out.

    Asked on every call, so that signing out, a changed password or a closed account takes
    effect at once and not when a token happens to expire.
    """

    user = models.ForeignKey("accounts.User", on_delete=models.CASCADE, related_name="api_sessions")
    device = models.CharField(_("app"), max_length=200, blank=True)
    address = models.CharField(_("from"), max_length=45, blank=True)
    #: The refresh token that is good now, and the one before it. Seeing the old one again
    #: means two people have the same token, and there is no telling which is the thief.
    digest = models.CharField(max_length=64)
    last_digest = models.CharField(max_length=64, blank=True)
    #: The user's password, as Django's own sessions remember it.
    auth_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField(_("ends"))
    last_used_at = models.DateTimeField(_("last used"), default=timezone.now)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-last_used_at"]
        verbose_name = _("app signed in")
        verbose_name_plural = _("apps signed in")
        indexes = [
            models.Index(fields=["tenant", "digest"]),
            models.Index(fields=["tenant", "last_digest"]),
        ]

    def __str__(self):
        return f"{self.user.full_name}, {self.device}"


class Webhook(TenantOwnedModel):
    """An address of somebody else's that is told when something happens here."""

    name = models.CharField(_("what it is for"), max_length=80)
    url = models.URLField(
        _("address"), max_length=500, help_text=_("Starts with https:// and can be reached from outside.")
    )
    events = models.JSONField(_("told about"), default=list)
    secret = EncryptedCharField(max_length=80, editable=False)
    is_active = models.BooleanField(_("in use"), default=True)
    created_by = user_key()
    #: When it last began to fail. Empty while it works.
    failing_since = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["name"]
        verbose_name = _("webhook")

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("integrations:webhook", args=[self.pk])

    @property
    def state(self):
        return "off" if not self.is_active else "failing" if self.failing_since else "on"

    def get_state_display(self):
        return {"off": _("Off"), "failing": _("Not answering"), "on": _("On")}[self.state]

    @property
    def state_class(self):
        return {"off": "badge-muted", "failing": "badge-danger", "on": "badge-success"}[self.state]

    @property
    def event_labels(self):
        return [EVENTS[name].label for name in EVENTS if name in self.events]


class DeliveryState(models.TextChoices):
    WAITING = "waiting", _("Waiting")
    SENDING = "sending", _("Going")
    DONE = "done", _("Delivered")
    FAILED = "failed", _("Given up")


class Delivery(TenantOwnedModel):
    webhook = models.ForeignKey(Webhook, on_delete=models.CASCADE, related_name="deliveries")
    #: What the receiver tells repeats by. The same on every try.
    uid = models.UUIDField(default=uuid.uuid4, editable=False)
    event = models.CharField(_("about"), max_length=40)
    body = models.TextField()
    state = models.CharField(max_length=8, choices=DeliveryState.choices, default=DeliveryState.WAITING)
    tries = models.PositiveSmallIntegerField(default=0)
    send_at = models.DateTimeField(default=timezone.now)
    status = models.PositiveSmallIntegerField(_("answer"), null=True, blank=True)
    error = models.CharField(_("why"), max_length=250, blank=True)
    done_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = _("webhook delivery")
        verbose_name_plural = _("webhook deliveries")
        indexes = [models.Index(fields=["tenant", "state", "send_at"])]

    def __str__(self):
        return f"{self.event} {self.uid}"

    @property
    def state_class(self):
        return {
            DeliveryState.WAITING: "badge-info",
            DeliveryState.SENDING: "badge-info",
            DeliveryState.DONE: "badge-success",
            DeliveryState.FAILED: "badge-danger",
        }[self.state]

    @property
    def event_label(self):
        return EVENTS[self.event].label if self.event in EVENTS else self.event
