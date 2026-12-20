"""Resolving a hospital's branding, cheaply.

Every page render needs the palette and the logo, so the result is cached per tenant and
invalidated by signals whenever branding changes. `resolve_branding` is the single entry
point; the context processor and the CSS writer both go through it.
"""

from dataclasses import dataclass, field

from django.conf import settings
from django.core.cache import cache

from apps.core.tenancy import tenant_context

from . import presets
from .color import adjust_for_contrast, contrast_ratio
from .models import SiteIdentity, ThemeMode, ThemePreset, ThemeSetting

CACHE_TTL = 60 * 60 * 6
SITE_KEY = "branding:site:{tenant_id}"
THEME_KEY = "branding:theme:{tenant_id}"


@dataclass
class FallbackIdentity:
    """Stands in before a hospital is known -- the login page, the marketing site."""

    site_name: str
    site_short_name: str = ""
    tagline: str = ""
    logo_light = None
    logo_dark = None
    logo_icon = None
    favicon = None
    palette = ""
    login_bg = None
    print_header = None
    address: str = ""
    city: str = ""
    country: str = ""
    phone: str = ""
    hotline: str = ""
    email: str = ""
    website: str = ""
    legal_name: str = ""
    registration_no: str = ""
    bin_vat_no: str = ""
    license_no: str = ""
    copyright_text: str = ""
    footer_note: str = ""

    @property
    def short_name(self):
        return self.site_short_name or self.site_name[:30]

    @property
    def wordmark(self):
        parts = [p for p in self.short_name.split() if p]
        return "".join(p[0] for p in parts[:3]).upper() or "H"


@dataclass
class Branding:
    site: object
    theme: dict = field(default_factory=dict)
    mode: str = ThemeMode.LIGHT
    allow_user_override: bool = True
    rtl: bool = False
    active_label: str = ""


def default_tokens():
    data = presets.BUILTIN_PRESETS[presets.DEFAULT_PRESET_KEY]
    return {k: v for k, v in data.items() if k != "label"}


def get_site_identity(tenant, create=True):
    """The hospital's identity row, created on first use so no screen renders empty."""
    if tenant is None:
        return None
    key = SITE_KEY.format(tenant_id=tenant.pk)
    identity = cache.get(key)
    if identity is None:
        # Callable with an explicit tenant from commands and Celery tasks, where there
        # is no ambient tenant -- so activate one rather than bypassing scoping.
        with tenant_context(tenant):
            identity = SiteIdentity.objects.first()
            if identity is None and create:
                identity = SiteIdentity(tenant=tenant, site_name=tenant.name)
                identity.save()
        if identity is not None:
            cache.set(key, identity, CACHE_TTL)
    return identity


def get_theme_setting(tenant, create=True):
    if tenant is None:
        return None
    key = THEME_KEY.format(tenant_id=tenant.pk)
    setting = cache.get(key)
    if setting is None:
        with tenant_context(tenant):
            setting = ThemeSetting.objects.select_related("preset").first()
            if setting is None and create:
                setting = ThemeSetting(tenant=tenant)
                setting.save()
        if setting is not None:
            cache.set(key, setting, CACHE_TTL)
    return setting


def platform_identity():
    """The system's own name and logo, set in the console, for pages with no hospital."""
    from apps.platform.models import PlatformIdentity

    found = PlatformIdentity.current()
    if found is None:
        identity = FallbackIdentity(
            site_name=getattr(settings, "PLATFORM_SITE_NAME", "Hospital Management System")
        )
        identity.palette = PlatformIdentity._meta.get_field("palette").default
        return identity
    identity = FallbackIdentity(
        site_name=found.site_name, site_short_name=found.site_short_name, tagline=found.tagline
    )
    identity.palette = found.palette
    identity.logo_light = found.logo or None
    identity.logo_icon = found.icon or found.logo or None
    identity.logo_dark = found.logo_dark or found.logo or None
    identity.favicon = found.icon or found.logo or None
    return identity


def resolve_branding(tenant=None, user=None):
    """What the page should look like for this request.

    Order of precedence: the staff member's own choice (if the hospital allows it),
    then the hospital's active palette, then the shipped default.
    """
    identity = get_site_identity(tenant)
    setting = get_theme_setting(tenant)

    if identity is None:
        identity = platform_identity()

    if setting is None:
        # No hospital: the console, the sign-in page and the public site, in the colours the
        # platform owner chose for this installation.
        key = getattr(identity, "palette", "") or presets.DEFAULT_PRESET_KEY
        data = presets.BUILTIN_PRESETS.get(key) or presets.BUILTIN_PRESETS[presets.DEFAULT_PRESET_KEY]
        return Branding(
            site=identity,
            theme={k: v for k, v in data.items() if k != "label"},
            mode=ThemeMode.LIGHT,
            active_label=data["label"],
        )

    tokens = setting.tokens()
    mode = setting.default_mode
    label = setting.active_label

    if setting.allow_user_override and user is not None and getattr(user, "is_authenticated", False):
        if getattr(user, "theme_mode", ""):
            mode = user.theme_mode
        preset = getattr(user, "theme_preset", None)
        if preset is not None and preset.tenant_id == tenant.pk:
            tokens = preset.tokens()
            label = preset.name

    return Branding(
        site=identity,
        theme=tokens,
        mode=mode,
        allow_user_override=setting.allow_user_override,
        rtl=setting.rtl,
        active_label=label,
    )


def invalidate(tenant_id):
    cache.delete_many([SITE_KEY.format(tenant_id=tenant_id), THEME_KEY.format(tenant_id=tenant_id)])


def clone_builtin(tenant, builtin_key, name=None):
    """Copy a shipped palette into a preset the hospital owns and can edit."""
    data = presets.BUILTIN_PRESETS.get(builtin_key)
    if data is None:
        raise ValueError(f"Unknown built-in palette: {builtin_key}")
    tokens = {k: v for k, v in data.items() if k != "label"}
    base_name = name or f"{data['label']} (copy)"
    with tenant_context(tenant):
        candidate, suffix = base_name, 2
        while ThemePreset.objects.filter(name=candidate).exists():
            candidate = f"{base_name} {suffix}"
            suffix += 1
        return ThemePreset.objects.create(tenant=tenant, name=candidate, based_on=builtin_key, **tokens)


#: Pairs the contrast guard checks before letting a palette go live.
CONTRAST_PAIRS = (
    ("text_inverse", "primary", "Text on primary buttons"),
    ("sidebar_text", "sidebar_bg", "Sidebar text"),
    ("sidebar_active_text", "sidebar_active_bg", "Active sidebar item"),
    ("text_primary", "surface_bg", "Text on cards"),
    ("text_muted", "surface_bg", "Muted text on cards"),
    ("topbar_text", "topbar_bg", "Topbar text"),
    ("text_primary", "body_bg", "Text on the page background"),
)


def contrast_report(tokens):
    """Which colour pairs fail WCAG AA, and what would fix them.

    Returned to the appearance editor so a hospital is told *before* saving that its
    staff will not be able to read the sidebar.
    """
    issues = []
    for fg_name, bg_name, label in CONTRAST_PAIRS:
        fg, bg = tokens.get(fg_name), tokens.get(bg_name)
        if not fg or not bg:
            continue
        ratio = contrast_ratio(fg, bg)
        if ratio < 4.5:
            issues.append(
                {
                    "label": label,
                    "foreground": fg_name,
                    "background": bg_name,
                    "ratio": ratio,
                    "suggestion": adjust_for_contrast(fg, bg),
                }
            )
    return issues
