from django import template
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from ..color import contrast_ratio as _contrast_ratio
from ..color import hex_to_rgb as _hex_to_rgb

register = template.Library()


@register.filter
def hex_to_rgb(value):
    """`#0f766e` -> `15, 118, 110`, for rgba() overlays in CSS."""
    try:
        return ", ".join(str(c) for c in _hex_to_rgb(value))
    except (ValueError, IndexError, TypeError):
        return "0, 0, 0"


@register.filter
def contrast_with(foreground, background):
    try:
        return _contrast_ratio(foreground, background)
    except (ValueError, IndexError, TypeError):
        return 0


@register.simple_tag(takes_context=True)
def site_logo(context, variant="light", css_class="brand-logo", alt=None):
    """The hospital's logo, with a fallback chain that never renders a broken image.

    requested variant -> light -> icon -> a text wordmark built from the short name.
    """
    site = context.get("brand")
    if site is None:
        return ""
    order = {
        "light": ("logo_light", "logo_icon", "logo_dark"),
        "dark": ("logo_dark", "logo_light", "logo_icon"),
        "icon": ("logo_icon", "logo_light", "logo_dark"),
    }.get(variant, ("logo_light", "logo_icon"))

    for name in order:
        image = getattr(site, name, None)
        if image:
            try:
                url = image.url
            except (ValueError, AttributeError):
                continue
            return format_html('<img src="{}" class="{}" alt="{}">', url, css_class, alt or site.site_name)
    return format_html('<span class="brand-wordmark {}">{}</span>', css_class, site.wordmark)


@register.simple_tag(takes_context=True)
def theme_root_style(context):
    """The `:root` custom properties for this hospital's palette.

    Every stylesheet in the project reads these and nothing else, which is why changing a
    colour here restyles tables, dropdowns, calendars, charts and printed PDFs at once.
    """
    theme = context.get("theme") or {}
    if not theme:
        return ""

    def rgb(name):
        try:
            return ", ".join(str(c) for c in _hex_to_rgb(theme.get(name, "#000000")))
        except (ValueError, IndexError, TypeError):
            return "0, 0, 0"

    shadow = {
        "none": "none",
        "soft": "0 1px 2px rgba(15, 23, 42, .06), 0 1px 3px rgba(15, 23, 42, .04)",
        "medium": "0 4px 6px -1px rgba(15, 23, 42, .1), 0 2px 4px -2px rgba(15, 23, 42, .06)",
        "strong": "0 10px 15px -3px rgba(15, 23, 42, .12), 0 4px 6px -4px rgba(15, 23, 42, .1)",
    }.get(theme.get("shadow_strength", "soft"), "none")
    gap = "0.5rem" if theme.get("density") == "compact" else "0.85rem"

    lines = [
        f"--primary:{theme.get('primary')}",
        f"--primary-hover:{theme.get('primary_hover')}",
        f"--primary-subtle:{theme.get('primary_subtle')}",
        f"--primary-rgb:{rgb('primary')}",
        f"--secondary:{theme.get('secondary')}",
        f"--accent:{theme.get('accent')}",
        f"--success:{theme.get('success')}",
        f"--info:{theme.get('info')}",
        f"--warning:{theme.get('warning')}",
        f"--danger:{theme.get('danger')}",
        f"--danger-rgb:{rgb('danger')}",
        f"--body-bg:{theme.get('body_bg')}",
        f"--surface-bg:{theme.get('surface_bg')}",
        f"--surface-alt-bg:{theme.get('surface_alt_bg')}",
        f"--border-color:{theme.get('border_color')}",
        f"--text-primary:{theme.get('text_primary')}",
        f"--text-muted:{theme.get('text_muted')}",
        f"--text-inverse:{theme.get('text_inverse')}",
        f"--sidebar-bg:{theme.get('sidebar_bg')}",
        f"--sidebar-text:{theme.get('sidebar_text')}",
        f"--sidebar-active-bg:{theme.get('sidebar_active_bg')}",
        f"--sidebar-active-text:{theme.get('sidebar_active_text')}",
        f"--sidebar-border:{theme.get('sidebar_border')}",
        f"--topbar-bg:{theme.get('topbar_bg')}",
        f"--topbar-text:{theme.get('topbar_text')}",
        f"--radius:{theme.get('border_radius')}rem",
        f"--font-sans:{theme.get('font_family')},system-ui,-apple-system,'Segoe UI',sans-serif",
        f"--fs-base:{theme.get('font_size_base')}rem",
        f"--sidebar-w:{theme.get('sidebar_width')}px",
        f"--shadow:{shadow}",
        f"--gap:{gap}",
    ]
    dark = [
        f"--body-bg:{theme.get('dark_body_bg')}",
        f"--surface-bg:{theme.get('dark_surface_bg')}",
        f"--surface-alt-bg:{theme.get('dark_surface_alt_bg')}",
        f"--border-color:{theme.get('dark_border_color')}",
        f"--text-primary:{theme.get('dark_text_primary')}",
        f"--text-muted:{theme.get('dark_text_muted')}",
        f"--sidebar-bg:{theme.get('dark_sidebar_bg')}",
        f"--sidebar-text:{theme.get('dark_sidebar_text')}",
        f"--sidebar-active-bg:{theme.get('dark_sidebar_active_bg')}",
        f"--topbar-bg:{theme.get('dark_topbar_bg')}",
        f"--topbar-text:{theme.get('dark_text_primary')}",
        # The palette's tint is made for white paper. Light text on it cannot be read.
        "--primary-subtle:color-mix(in srgb, var(--primary) 24%, var(--surface-bg))",
    ]
    css = ":root{" + ";".join(lines) + "}\n"
    css += '[data-theme="dark"]{' + ";".join(dark) + "}"
    return mark_safe(f'<style id="theme-root">{css}</style>')  # noqa: S308 - values are hex-validated


#: Which uploaded image stands in for each use, best first.
IMAGE_ORDER = {
    "favicon": ("favicon", "logo_icon", "logo_light"),
    "touch": ("logo_icon", "favicon"),
    "share": ("logo_light", "logo_icon", "logo_dark"),
}


@register.simple_tag(takes_context=True)
def brand_image(context, use="favicon", absolute=False):
    """The URL of the uploaded image for a browser tab, a phone's home screen or a link preview;
    empty when nothing suitable was uploaded, so the template keeps its shipped icon."""
    site = context.get("brand")
    for name in IMAGE_ORDER.get(use, ()):
        image = getattr(site, name, None) if site is not None else None
        if not image:
            continue
        try:
            url = image.url
        except (ValueError, AttributeError):
            continue
        request = context.get("request")
        return request.build_absolute_uri(url) if absolute and request is not None else url
    return ""
