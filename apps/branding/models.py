"""Per-tenant branding and theme.

Each hospital owns its identity (name, logos, letterhead) and its palette. Nothing here
is global: two hospitals on the same installation render in completely different colours
from the same templates.
"""

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core import uploads
from apps.core.choices import Density, ShadowStrength, ThemeMode
from apps.core.models import TenantOwnedModel
from apps.core.storage import tenant_upload_to

from . import presets
from .color import HEX_VALIDATOR


def ColorField(verbose_name, default, **kwargs):  # noqa: N802 - reads like a field class
    return models.CharField(verbose_name, max_length=7, default=default, validators=[HEX_VALIDATOR], **kwargs)


class SiteIdentity(TenantOwnedModel):
    """Who this hospital is: the name, logos and legal block on every screen and document."""

    site_name = models.CharField(_("hospital name"), max_length=120)
    site_short_name = models.CharField(
        _("short name"), max_length=30, blank=True, help_text=_("Shown on the collapsed sidebar.")
    )
    tagline = models.CharField(_("tagline"), max_length=160, blank=True)
    default_language = models.CharField(
        _("language"),
        max_length=5,
        choices=settings.LANGUAGES,
        default="en",
        help_text=_("What staff see until they choose their own, and what the login page starts in."),
    )

    logo_light = models.ImageField(
        _("logo (light)"),
        upload_to=tenant_upload_to("branding"),
        validators=[uploads.check_image],
        blank=True,
    )
    logo_dark = models.ImageField(
        _("logo (dark)"), upload_to=tenant_upload_to("branding"), validators=[uploads.check_image], blank=True
    )
    logo_icon = models.ImageField(
        _("square icon"),
        upload_to=tenant_upload_to("branding"),
        validators=[uploads.check_image],
        blank=True,
        help_text=_("Used on the collapsed sidebar and as a fallback."),
    )
    favicon = models.ImageField(
        _("favicon"), upload_to=tenant_upload_to("branding"), validators=[uploads.check_image], blank=True
    )
    login_bg = models.ImageField(
        _("login background"),
        upload_to=tenant_upload_to("branding"),
        validators=[uploads.check_image],
        blank=True,
    )
    print_header = models.ImageField(
        _("letterhead"),
        upload_to=tenant_upload_to("branding"),
        validators=[uploads.check_image],
        blank=True,
        help_text=_("Printed at the top of prescriptions, lab reports and invoices."),
    )

    legal_name = models.CharField(_("registered name"), max_length=200, blank=True)
    registration_no = models.CharField(_("registration no"), max_length=60, blank=True)
    bin_vat_no = models.CharField(_("BIN / VAT no"), max_length=60, blank=True)
    license_no = models.CharField(_("licence no"), max_length=60, blank=True)

    address = models.TextField(_("address"), blank=True)
    city = models.CharField(_("city"), max_length=80, blank=True)
    country = models.CharField(_("country"), max_length=80, blank=True)
    phone = models.CharField(_("phone"), max_length=40, blank=True)
    hotline = models.CharField(_("hotline"), max_length=40, blank=True)
    email = models.EmailField(_("email"), blank=True)
    website = models.URLField(_("website"), blank=True)

    copyright_text = models.CharField(_("copyright line"), max_length=160, blank=True)
    footer_note = models.CharField(_("footer note"), max_length=200, blank=True)

    class Meta:
        verbose_name = _("site identity")
        verbose_name_plural = _("site identity")
        constraints = [
            models.UniqueConstraint(fields=["tenant"], name="one_site_identity_per_tenant"),
        ]

    def __str__(self):
        return self.site_name

    @property
    def short_name(self):
        return self.site_short_name or self.site_name[:30]

    @property
    def wordmark(self):
        """Initials used when a hospital has uploaded no logo at all."""
        parts = [p for p in self.short_name.split() if p]
        return "".join(p[0] for p in parts[:3]).upper() or "H"


class ThemePreset(TenantOwnedModel):
    """A palette this hospital owns, usually cloned from a built-in and then tweaked."""

    name = models.CharField(_("name"), max_length=60)
    based_on = models.CharField(_("cloned from"), max_length=40, blank=True)

    # --- brand -------------------------------------------------------------
    primary = ColorField(_("primary"), "#0f766e")
    primary_hover = ColorField(_("primary (hover)"), "#0d6259")
    primary_subtle = ColorField(_("primary (subtle)"), "#ccfbf1")
    secondary = ColorField(_("secondary"), "#64748b")
    accent = ColorField(_("accent"), "#f59e0b")

    # --- status ------------------------------------------------------------
    success = ColorField(_("success"), "#16a34a")
    info = ColorField(_("info"), "#0284c7")
    warning = ColorField(_("warning"), "#d97706")
    danger = ColorField(_("danger"), "#dc2626")

    # --- surfaces ----------------------------------------------------------
    body_bg = ColorField(_("page background"), "#f5f7fa")
    surface_bg = ColorField(_("card background"), "#ffffff")
    surface_alt_bg = ColorField(_("alternate surface"), "#f8fafc")
    border_color = ColorField(_("borders"), "#e2e8f0")
    text_primary = ColorField(_("text"), "#0f172a")
    text_muted = ColorField(_("muted text"), "#64748b")
    text_inverse = ColorField(_("text on primary"), "#ffffff")

    # --- chrome ------------------------------------------------------------
    sidebar_bg = ColorField(_("sidebar background"), "#0f3b38")
    sidebar_text = ColorField(_("sidebar text"), "#cbd5e1")
    sidebar_active_bg = ColorField(_("sidebar active"), "#0f766e")
    sidebar_active_text = ColorField(_("sidebar active text"), "#ffffff")
    sidebar_border = ColorField(_("sidebar border"), "#0f3b38")
    topbar_bg = ColorField(_("topbar background"), "#ffffff")
    topbar_text = ColorField(_("topbar text"), "#0f172a")

    # --- dark mode ---------------------------------------------------------
    dark_body_bg = ColorField(_("dark page background"), "#0b1120")
    dark_surface_bg = ColorField(_("dark card background"), "#111827")
    dark_surface_alt_bg = ColorField(_("dark alternate surface"), "#1f2937")
    dark_border_color = ColorField(_("dark borders"), "#1f2937")
    dark_text_primary = ColorField(_("dark text"), "#e5e7eb")
    dark_text_muted = ColorField(_("dark muted text"), "#9ca3af")
    dark_sidebar_bg = ColorField(_("dark sidebar"), "#0b1120")
    dark_sidebar_text = ColorField(_("dark sidebar text"), "#9ca3af")
    dark_sidebar_active_bg = ColorField(_("dark sidebar active"), "#0f766e")
    dark_topbar_bg = ColorField(_("dark topbar"), "#111827")

    # --- shape & type ------------------------------------------------------
    border_radius = models.DecimalField(
        _("corner radius (rem)"),
        max_digits=3,
        decimal_places=2,
        default=0.5,
        validators=[MinValueValidator(0), MaxValueValidator(2)],
    )
    font_family = models.CharField(_("font"), max_length=60, default="Inter")
    font_size_base = models.DecimalField(
        _("base font size (rem)"),
        max_digits=3,
        decimal_places=2,
        default=0.95,
        validators=[MinValueValidator(0.75), MaxValueValidator(1.25)],
    )
    sidebar_width = models.PositiveIntegerField(
        _("sidebar width (px)"),
        default=260,
        validators=[MinValueValidator(180), MaxValueValidator(360)],
    )
    density = models.CharField(
        _("density"), max_length=12, choices=Density.choices, default=Density.COMFORTABLE
    )
    shadow_strength = models.CharField(
        _("shadows"), max_length=10, choices=ShadowStrength.choices, default=ShadowStrength.SOFT
    )

    class Meta:
        ordering = ["name"]
        verbose_name = _("theme preset")
        verbose_name_plural = _("theme presets")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "name"], name="unique_preset_name_per_tenant"),
        ]

    def __str__(self):
        return self.name

    def tokens(self):
        """Flatten to the dict the templates and the CSS writer consume."""
        return {name: getattr(self, name) for name in presets.TOKEN_NAMES}


class ThemeSetting(TenantOwnedModel):
    """Which palette this hospital is currently wearing."""

    preset = models.ForeignKey(
        ThemePreset,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="active_for",
        verbose_name=_("custom preset"),
    )
    builtin_key = models.CharField(
        _("built-in palette"),
        max_length=40,
        blank=True,
        default=presets.DEFAULT_PRESET_KEY,
        help_text=_("Used when no custom preset is selected."),
    )
    default_mode = models.CharField(
        _("default mode"), max_length=10, choices=ThemeMode.choices, default=ThemeMode.LIGHT
    )
    allow_user_override = models.BooleanField(_("let staff choose their own theme"), default=True)
    rtl = models.BooleanField(_("right-to-left layout"), default=False)

    class Meta:
        verbose_name = _("theme setting")
        verbose_name_plural = _("theme settings")
        constraints = [
            models.UniqueConstraint(fields=["tenant"], name="one_theme_setting_per_tenant"),
        ]

    def __str__(self):
        return f"Theme for {self.tenant_id}"

    def tokens(self):
        if self.preset_id:
            return self.preset.tokens()
        data = (
            presets.BUILTIN_PRESETS.get(self.builtin_key)
            or presets.BUILTIN_PRESETS[presets.DEFAULT_PRESET_KEY]
        )
        return {k: v for k, v in data.items() if k != "label"}

    @property
    def active_label(self):
        if self.preset_id:
            return self.preset.name
        data = presets.BUILTIN_PRESETS.get(self.builtin_key)
        return data["label"] if data else presets.BUILTIN_PRESETS[presets.DEFAULT_PRESET_KEY]["label"]
