from .services import resolve_branding


def branding(request):
    """Puts `brand`, `theme` and `theme_mode` into every template.

    Named `brand`, not `site`: Django's own auth views (LoginView, the password-reset
    views) inject a `site` of their own from django.contrib.sites, and a view's context
    beats a context processor -- which silently replaced the hospital's logo and name on
    the sign-in page, of all places.
    """
    resolved = resolve_branding(
        tenant=getattr(request, "tenant", None),
        user=getattr(request, "user", None),
    )
    return {
        "brand": resolved.site,
        "theme": resolved.theme,
        "theme_mode": resolved.mode,
        "theme_label": resolved.active_label,
        "theme_user_override_allowed": resolved.allow_user_override,
        "theme_rtl": resolved.rtl,
    }
