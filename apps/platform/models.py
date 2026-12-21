"""Models the platform team owns.

Tenancy, deliberately mixed:

* `Announcement` is platform-wide -- one message shown to many hospitals -- so it is
  exempt from tenant ownership and targets hospitals through an explicit M2M.
* `SupportTicket`, `TicketMessage` and `ImpersonationSession` are **tenant-owned**,
  because each belongs to exactly one hospital. That the platform team reads them does
  not make them platform data; it just means the console reads across hospitals with
  `bypass_tenant()`, which only this app may do. The useful side effect is that a
  hospital can see its own tickets, and its own impersonation history -- someone looking
  at your patient records should be something you can audit.
"""

from django.conf import settings
from django.core.cache import cache
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.branding import presets
from apps.core import uploads
from apps.core.models import TenantOwnedModel, TimeStampedModel


class AnnouncementLevel(models.TextChoices):
    INFO = "info", _("Information")
    SUCCESS = "success", _("Good news")
    WARNING = "warning", _("Warning")
    DANGER = "danger", _("Urgent")


class Announcement(TimeStampedModel):
    """A message from the platform team, shown inside hospitals' dashboards."""

    title = models.CharField(_("title"), max_length=140)
    body = models.TextField(_("message"))
    level = models.CharField(
        _("level"), max_length=10, choices=AnnouncementLevel.choices, default=AnnouncementLevel.INFO
    )
    is_maintenance = models.BooleanField(
        _("maintenance notice"), default=False, help_text=_("Shown as a strip across the top of every page.")
    )
    starts_at = models.DateTimeField(_("show from"), default=timezone.now)
    ends_at = models.DateTimeField(_("show until"), null=True, blank=True)
    is_published = models.BooleanField(_("published"), default=False)

    tenants = models.ManyToManyField(
        "tenants.Tenant",
        blank=True,
        related_name="announcements",
        verbose_name=_("hospitals"),
        help_text=_("Leave empty to show it to every hospital."),
    )
    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["-starts_at"]
        verbose_name = _("announcement")
        verbose_name_plural = _("announcements")

    def __str__(self):
        return self.title

    @property
    def is_live(self):
        now = timezone.now()
        return self.is_published and self.starts_at <= now and (self.ends_at is None or self.ends_at >= now)

    @classmethod
    def live_for(cls, tenant):
        """Published, in date, and either global or aimed at this hospital."""
        now = timezone.now()
        qs = (
            cls.objects.filter(is_published=True, starts_at__lte=now)
            .filter(models.Q(ends_at__isnull=True) | models.Q(ends_at__gte=now))
            .filter(models.Q(tenants__isnull=True) | models.Q(tenants=tenant))
            .distinct()
        )
        return qs


class TicketStatus(models.TextChoices):
    OPEN = "open", _("Open")
    WAITING = "waiting", _("Waiting on hospital")
    RESOLVED = "resolved", _("Resolved")
    CLOSED = "closed", _("Closed")


class TicketPriority(models.TextChoices):
    LOW = "low", _("Low")
    NORMAL = "normal", _("Normal")
    HIGH = "high", _("High")
    URGENT = "urgent", _("Urgent")


class SupportTicket(TenantOwnedModel):
    """A hospital's request for help."""

    reference = models.CharField(_("reference"), max_length=20)
    subject = models.CharField(_("subject"), max_length=160)
    status = models.CharField(
        _("status"), max_length=10, choices=TicketStatus.choices, default=TicketStatus.OPEN
    )
    priority = models.CharField(
        _("priority"), max_length=10, choices=TicketPriority.choices, default=TicketPriority.NORMAL
    )
    opened_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    assigned_to = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_tickets",
        verbose_name=_("assigned to"),
    )
    closed_at = models.DateTimeField(_("closed"), null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("support ticket")
        verbose_name_plural = _("support tickets")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "reference"], name="uniq_ticket_reference"),
        ]

    def __str__(self):
        return f"{self.reference} {self.subject}"

    @property
    def is_open(self):
        return self.status in {TicketStatus.OPEN, TicketStatus.WAITING}


class TicketMessage(TenantOwnedModel):
    """One reply on a ticket, from either side."""

    ticket = models.ForeignKey("platform.SupportTicket", on_delete=models.CASCADE, related_name="messages")
    author = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    body = models.TextField(_("message"))
    from_platform = models.BooleanField(_("from the platform team"), default=False)
    is_internal = models.BooleanField(
        _("internal note"), default=False, help_text=_("Visible to the platform team only.")
    )

    class Meta:
        ordering = ["created_at"]
        verbose_name = _("ticket message")
        verbose_name_plural = _("ticket messages")

    def __str__(self):
        return f"Message on {self.ticket_id}"


class ImpersonationSession(TenantOwnedModel):
    """A record of platform staff viewing a hospital as one of its own users.

    Written when "view as" starts and closed when it stops. Tenant-owned on purpose: the
    hospital being looked at can see this list. Impersonation is read-only -- see
    `apps.platform.middleware` -- so there is no question of an entry in a patient's
    record having been written by someone outside the hospital.
    """

    actor = models.ForeignKey(
        "accounts.User",
        on_delete=models.CASCADE,
        related_name="impersonations",
        verbose_name=_("platform user"),
    )
    reason = models.CharField(_("reason"), max_length=200)
    started_at = models.DateTimeField(_("started"), default=timezone.now)
    ended_at = models.DateTimeField(_("ended"), null=True, blank=True)
    ip_address = models.GenericIPAddressField(_("IP address"), null=True, blank=True)
    user_agent = models.CharField(_("browser"), max_length=300, blank=True)

    class Meta:
        ordering = ["-started_at"]
        verbose_name = _("impersonation")
        verbose_name_plural = _("impersonations")

    def __str__(self):
        return f"{self.actor} viewed {self.tenant} at {timezone.localtime(self.started_at):%Y-%m-%d %H:%M}"

    @property
    def is_active(self):
        return self.ended_at is None

    @property
    def duration(self):
        return (self.ended_at or timezone.now()) - self.started_at


class PlatformIdentity(models.Model):
    """The system's own name and logo: the sign-in page, the console, every page before a hospital
    is known. One row; a hospital's own Branding still wins inside that hospital."""

    CACHE_KEY = "platform:identity"

    site_name = models.CharField(_("system name"), max_length=120, default="Hospital Management System")
    site_short_name = models.CharField(
        _("short name"), max_length=30, blank=True, help_text=_("For narrow places such as the menu.")
    )
    tagline = models.CharField(_("tagline"), max_length=160, blank=True)
    palette = models.CharField(
        _("colours"),
        max_length=40,
        choices=presets.builtin_choices(),
        default="studio-violet",
        help_text=_(
            "The colours of the console, the sign-in page and the public website. "
            "Each hospital keeps its own colours."
        ),
    )
    logo = models.ImageField(
        _("logo"),
        upload_to="platform/branding/",
        validators=[uploads.check_image],
        blank=True,
        help_text=_("Shown on the sign-in page. PNG, JPG or WebP, ideally wide, on a clear background."),
    )
    logo_dark = models.ImageField(
        _("logo for dark backgrounds"),
        upload_to="platform/branding/",
        validators=[uploads.check_image],
        blank=True,
        help_text=_("Shown on the dark menu of the console. Leave empty to use the logo above."),
    )
    icon = models.ImageField(
        _("square icon"),
        upload_to="platform/branding/",
        validators=[uploads.check_image],
        blank=True,
        help_text=_(
            "For the browser tab and a phone's home screen. Square, at least 192 x 192. "
            "Leave empty to use the logo."
        ),
    )
    demo_video = models.FileField(
        _("website video"),
        upload_to="platform/video/",
        blank=True,
        help_text=_(
            "A tour of the system, shown on the public website. Put in place with manage.py site_video."
        ),
    )
    demo_poster = models.ImageField(
        _("picture before the video plays"), upload_to="platform/video/", blank=True
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        verbose_name = _("system name and logo")
        verbose_name_plural = _("system name and logo")

    def __str__(self):
        return self.site_name

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        cache.delete(self.CACHE_KEY)

    @classmethod
    def current(cls):
        found = cache.get(cls.CACHE_KEY)
        if found is None:
            found = cls.objects.order_by("pk").first() or False
            cache.set(cls.CACHE_KEY, found, 300)
        return found or None


class AppKind(models.TextChoices):
    """The apps a hospital's people can download, in the order the download page shows them."""

    STAFF_ANDROID = "staff_android", _("Staff app for Android")
    STAFF_WINDOWS = "staff_windows", _("Staff app for Windows")
    STAFF_MAC = "staff_mac", _("Staff app for macOS")
    STAFF_LINUX = "staff_linux", _("Staff app for Linux")
    PATIENT_ANDROID = "patient_android", _("Patient app for Android")


#: What each kind of app may be, and how its first bytes start (None: no fixed start).
APP_FILES = {
    AppKind.STAFF_ANDROID: {".apk": b"PK\x03\x04"},
    AppKind.PATIENT_ANDROID: {".apk": b"PK\x03\x04"},
    AppKind.STAFF_WINDOWS: {".exe": b"MZ", ".msi": b"\xd0\xcf\x11\xe0"},
    AppKind.STAFF_MAC: {".dmg": None, ".zip": b"PK\x03\x04"},
    AppKind.STAFF_LINUX: {".appimage": b"\x7fELF", ".deb": b"!<arch>"},
}
APP_MAX_MB = 400


def app_file_path(instance, filename):
    return f"platform/apps/{filename}"


class AppDownload(models.Model):
    """One app file every hospital's staff can download from **Get the app**: uploaded here by
    the platform's owner, or a link to where it is kept when it is too big to upload."""

    kind = models.CharField(_("app"), max_length=20, choices=AppKind.choices, unique=True)
    file = models.FileField(_("file"), upload_to=app_file_path, max_length=200, blank=True)
    link = models.URLField(
        _("or a link to it"),
        max_length=500,
        blank=True,
        help_text=_("Where it can be downloaded instead, for a file too big to upload here."),
    )
    version = models.CharField(_("version"), max_length=30, blank=True)
    note = models.CharField(_("note"), max_length=200, blank=True, help_text=_("Shown under the button."))
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        verbose_name = _("app to download")
        verbose_name_plural = _("apps to download")

    def __str__(self):
        return self.get_kind_display()

    @property
    def url(self):
        if self.file:
            return self.file.url
        return self.link

    @property
    def size_mb(self):
        try:
            return round(self.file.size / (1024 * 1024), 1) if self.file else None
        except OSError:
            return None

    @classmethod
    def offered(cls):
        """{kind: row} for every app there is something to download for."""
        return {row.kind: row for row in cls.objects.all() if row.file or row.link}
