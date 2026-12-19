"""Headers every page is sent with, and signing out somebody who walked away.

The content-security policy names the only places scripts, styles and fonts may come from:
this site and the two CDNs the pages use. Pages still carry inline scripts and styles, so
those are allowed; once the CDN files are kept here and the inline scripts carry a nonce,
'unsafe-inline' can go.
"""

import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.views import redirect_to_login
from django.utils.translation import gettext as _

CDNS = ("https://cdn.jsdelivr.net", "https://cdn.datatables.net")


def policy():
    extra = " ".join(getattr(settings, "CSP_EXTRA_SOURCES", ()))
    cdns = " ".join(CDNS)
    return "; ".join(
        [
            "default-src 'self'",
            f"script-src 'self' 'unsafe-inline' {cdns} {extra}".strip(),
            f"style-src 'self' 'unsafe-inline' {cdns} {extra}".strip(),
            f"font-src 'self' data: {cdns}",
            "img-src 'self' data: blob:",
            f"connect-src 'self' {cdns}",
            "worker-src 'self'",
            "manifest-src 'self'",
            "object-src 'none'",
            "base-uri 'self'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        ]
    )


class SecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self.csp = policy()

    def __call__(self, request):
        response = self.get_response(request)
        if getattr(settings, "CSP_ENABLED", True):
            name = (
                "Content-Security-Policy-Report-Only"
                if getattr(settings, "CSP_REPORT_ONLY", False)
                else ("Content-Security-Policy")
            )
            response.headers.setdefault(name, self.csp)
        response.headers.setdefault(
            "Permissions-Policy", "camera=(self), microphone=(), geolocation=(), payment=()"
        )
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response


class IdleTimeoutMiddleware:
    """Signs out a session nobody has used for `SESSION_IDLE_MINUTES`.

    A ward computer is left signed in when the nurse is called away; the next person should
    not find the last one's patients open. The last use is written at most once a minute.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        minutes = getattr(settings, "SESSION_IDLE_MINUTES", 0)
        user = getattr(request, "user", None)
        if minutes and user is not None and user.is_authenticated and hasattr(request, "session"):
            now, last = int(time.time()), request.session.get("last_used")
            if last and now - last > minutes * 60:
                logout(request)
                messages.info(
                    request, _("You were signed out after %(n)s minutes without use.") % {"n": minutes}
                )
                if (
                    request.path.startswith("/api/")
                    or request.headers.get("x-requested-with") == "XMLHttpRequest"
                ):
                    from django.http import JsonResponse

                    return JsonResponse({"detail": "signed out"}, status=401)
                return redirect_to_login(request.get_full_path())
            if not last or now - last >= 60:
                request.session["last_used"] = now
        return self.get_response(request)
