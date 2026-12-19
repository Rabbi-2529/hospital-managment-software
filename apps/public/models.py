"""What strangers leave behind on the public website.

Neither model can be tenant-owned: both exist *before* the hospital does. That is the
same reason `accounts.User` is exempt, and it is recorded in
`settings.TENANCY_EXEMPT_MODELS`.
"""

import secrets

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TimeStampedModel


def new_token():
    return secrets.token_urlsafe(32)


class SignupStatus(models.TextChoices):
    UNVERIFIED = "unverified", _("Awaiting email verification")
    VERIFIED = "verified", _("Verified, not yet provisioned")
    PROVISIONED = "provisioned", _("Hospital created")
    REJECTED = "rejected", _("Rejected")


class SignupRequest(TimeStampedModel):
    """One attempt to start a hospital on the platform.

    The hospital is **not** created until the email is verified. Provisioning first
    would let anyone fill the installation with hospitals named after someone else, and
    would burn the slug they wanted.
    """

    hospital_name = models.CharField(_("hospital name"), max_length=150)
    slug = models.SlugField(_("subdomain"), max_length=60)
    admin_name = models.CharField(_("your name"), max_length=150)
    admin_email = models.EmailField(_("work email"))
    phone = models.CharField(_("phone"), max_length=20, blank=True)
    country = models.CharField(_("country"), max_length=60, blank=True)
    plan = models.ForeignKey(
        "subscriptions.Plan", on_delete=models.SET_NULL, null=True, blank=True, related_name="signups"
    )

    token = models.CharField(_("verification token"), max_length=64, default=new_token, unique=True)
    status = models.CharField(
        _("status"), max_length=12, choices=SignupStatus.choices, default=SignupStatus.UNVERIFIED
    )
    verified_at = models.DateTimeField(_("verified"), null=True, blank=True)
    tenant = models.ForeignKey(
        "tenants.Tenant", on_delete=models.SET_NULL, null=True, blank=True, related_name="signup_requests"
    )
    ip_address = models.GenericIPAddressField(_("IP address"), null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("signup request")
        verbose_name_plural = _("signup requests")

    def __str__(self):
        return f"{self.hospital_name} <{self.admin_email}>"

    @property
    def is_verified(self):
        return self.verified_at is not None

    def mark_verified(self):
        self.verified_at = timezone.now()
        self.status = SignupStatus.VERIFIED
        self.save(update_fields=["verified_at", "status", "updated_at"])


class DemoRequest(TimeStampedModel):
    """ "Show me the system" -- a lead for the sales team, nothing more."""

    name = models.CharField(_("name"), max_length=150)
    hospital = models.CharField(_("hospital"), max_length=150)
    email = models.EmailField(_("email"))
    phone = models.CharField(_("phone"), max_length=20, blank=True)
    beds = models.PositiveIntegerField(_("beds"), null=True, blank=True)
    message = models.TextField(_("message"), blank=True)
    is_handled = models.BooleanField(_("handled"), default=False)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("demo request")
        verbose_name_plural = _("demo requests")

    def __str__(self):
        return f"{self.hospital} ({self.name})"
