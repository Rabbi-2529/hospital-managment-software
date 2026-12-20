"""The custom user model.

Set in stone from Phase 0 because Django cannot swap `AUTH_USER_MODEL` later.

Login is by **email, unique across the installation**. That keeps authentication
unambiguous before a tenant is known (no subdomain needed, no cross-tenant collision on
a username like "admin"). The trade-off: one email is one hospital account. Phase 2 can
add a membership table if staff need to work at two hospitals under one login.
"""

from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core import uploads
from apps.core.choices import Gender, ThemeMode
from apps.core.models import TenantOwnedModel, TimeStampedModel
from apps.core.storage import tenant_upload_to

from .managers import UserManager


class User(AbstractBaseUser, PermissionsMixin):
    email = models.EmailField(_("email address"), unique=True)
    full_name = models.CharField(_("full name"), max_length=150)
    phone = models.CharField(_("phone"), max_length=20, blank=True)

    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="users",
        verbose_name=_("hospital"),
        help_text=_("Empty only for platform staff."),
    )
    is_platform_staff = models.BooleanField(
        _("platform staff"),
        default=False,
        help_text=_("Runs the SaaS itself. Never appears in a hospital's staff list."),
    )

    is_active = models.BooleanField(_("active"), default=True)
    is_staff = models.BooleanField(_("django admin access"), default=False)
    language = models.CharField(_("language"), max_length=5, blank=True)
    date_joined = models.DateTimeField(_("date joined"), default=timezone.now)

    roles = models.ManyToManyField("accounts.Role", blank=True, related_name="users", verbose_name=_("roles"))

    # Personal appearance choice, honoured only while the hospital allows overrides.
    theme_mode = models.CharField(_("theme mode"), max_length=10, choices=ThemeMode.choices, blank=True)
    theme_preset = models.ForeignKey(
        "branding.ThemePreset",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("preferred palette"),
    )

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["full_name"]

    class Meta:
        ordering = ["full_name"]
        verbose_name = _("user")
        verbose_name_plural = _("users")
        constraints = [
            # Exactly one of the two worlds: platform staff have no hospital,
            # hospital staff always have one.
            models.CheckConstraint(
                condition=models.Q(is_platform_staff=True, tenant__isnull=True)
                | models.Q(is_platform_staff=False, tenant__isnull=False),
                name="user_tenant_matches_role",
            ),
        ]

    def __str__(self):
        return f"{self.full_name} <{self.email}>"

    def clean(self):
        super().clean()
        if self.is_platform_staff and self.tenant_id:
            raise ValidationError({"tenant": _("Platform staff must not belong to a hospital.")})
        if not self.is_platform_staff and not self.tenant_id:
            raise ValidationError({"tenant": _("Hospital staff must belong to a hospital.")})
        if not self.is_platform_staff and self.is_active and self._takes_a_seat():
            from apps.licensing.state import validate_room

            validate_room("users")

    def _takes_a_seat(self):
        """New, or turned back on: either way one more staff account in use."""
        if self._state.adding or not self.pk:
            return True
        return not type(self)._base_manager.filter(pk=self.pk, is_active=True).exists()

    def get_full_name(self):
        return self.full_name

    @property
    def photo_url(self):
        """The person's picture (My profile, or the staff record), or empty."""
        try:
            photo = self.staff_profile.photo
        except ObjectDoesNotExist:
            return ""
        try:
            return photo.url if photo else ""
        except ValueError:
            return ""

    def get_short_name(self):
        return self.full_name.split(" ")[0] if self.full_name else self.email


class Role(TenantOwnedModel):
    """A named bundle of permissions inside one hospital.

    Django groups are global, so two hospitals could not both have a "Doctor" group
    without colliding. Roles are tenant-owned, which is why this project does not use
    `auth.Group` for hospital staff.
    """

    name = models.CharField(_("role"), max_length=60)
    description = models.CharField(_("description"), max_length=200, blank=True)
    is_system = models.BooleanField(
        _("system role"),
        default=False,
        help_text=_("Seeded with the hospital. Can be edited but not deleted."),
    )
    permissions = models.ManyToManyField(
        "auth.Permission", blank=True, related_name="roles", verbose_name=_("permissions")
    )

    class Meta:
        ordering = ["name"]
        verbose_name = _("role")
        verbose_name_plural = _("roles")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "name"], name="unique_role_name_per_tenant"),
        ]

    def __str__(self):
        return self.name


class StaffProfile(TenantOwnedModel):
    """Employment-side details for a member of hospital staff."""

    user = models.OneToOneField(
        "accounts.User", on_delete=models.CASCADE, related_name="staff_profile", verbose_name=_("user")
    )
    employee_code = models.CharField(_("employee code"), max_length=30, blank=True)
    photo = models.ImageField(
        _("photo"), upload_to=tenant_upload_to("staff"), blank=True, validators=[uploads.check_image]
    )
    designation = models.CharField(_("designation"), max_length=80, blank=True)
    gender = models.CharField(_("gender"), max_length=10, choices=Gender.choices, blank=True)
    date_of_birth = models.DateField(_("date of birth"), null=True, blank=True)
    joining_date = models.DateField(_("joining date"), null=True, blank=True)
    address = models.TextField(_("address"), blank=True)
    emergency_contact_name = models.CharField(_("emergency contact"), max_length=120, blank=True)
    emergency_contact_phone = models.CharField(_("emergency phone"), max_length=20, blank=True)
    notes = models.TextField(_("notes"), blank=True)

    class Meta:
        verbose_name = _("staff profile")
        verbose_name_plural = _("staff profiles")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "employee_code"],
                condition=models.Q(employee_code__gt=""),
                name="unique_employee_code_per_tenant",
            ),
        ]

    def __str__(self):
        return self.user.full_name


class LoginActivity(TimeStampedModel):
    """Every sign-in attempt, successful or not.

    Deliberately NOT tenant-owned: it also records platform staff, who belong to no
    hospital, and failed attempts for addresses that match no user at all. Listed in
    `settings.TENANCY_EXEMPT_MODELS`. Hospital-facing views must go through
    `LoginActivity.for_tenant(tenant)` -- a test enforces that they do.
    """

    class Result(models.TextChoices):
        SUCCESS = "success", _("Signed in")
        FAILED = "failed", _("Failed")
        LOCKED = "locked", _("Blocked")

    tenant = models.ForeignKey(
        "tenants.Tenant", on_delete=models.CASCADE, null=True, blank=True, related_name="login_activity"
    )
    user = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="login_activity"
    )
    email_attempted = models.EmailField(_("email"), blank=True)
    result = models.CharField(_("result"), max_length=10, choices=Result.choices)
    ip_address = models.GenericIPAddressField(_("IP address"), null=True, blank=True)
    user_agent = models.CharField(_("browser"), max_length=300, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("login activity")
        verbose_name_plural = _("login activity")
        indexes = [models.Index(fields=["tenant", "-created_at"])]

    def __str__(self):
        return f"{self.email_attempted} {self.result}"

    @classmethod
    def for_tenant(cls, tenant):
        return cls.objects.filter(tenant=tenant)
