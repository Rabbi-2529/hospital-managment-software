"""The subscription gate.

What a hospital in each state may do, and the reasoning:

* **trial / active** -- everything.
* **grace** (payment late, inside the grace window) -- everything, with a banner. A
  hospital must not lose access to a patient's record because an invoice is a day late.
* **expired** -- read-only. Staff can still open and print existing records; they cannot
  create new ones. Taking records away entirely would be indefensible, and in several
  countries unlawful.
* **suspended / pending** -- the subscription screen only.

The gate never touches platform staff, the public site, sign-in or the subscription screens
themselves, or a hospital would be able to lock itself out of the page that fixes it.

Platform staff are skipped outright, impersonation included: support has to be able to
look at a suspended hospital, which is usually the very reason they are looking.
"""

from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext as _

from apps.licensing.state import allows_writing

#: URL namespaces that stay reachable whatever the subscription says. The patient portal asks
#: for itself: it is about the hospital whose portal it is, not the one whose staff member
#: happens to be signed in on the same computer. So does the API, which knows its hospital only
#: from the token.
ALWAYS_ALLOWED_NAMESPACES = {"platform", "public", "subscription", "portal", "api"}

#: Individual views that stay reachable. The `accounts` namespace is deliberately NOT
#: exempt as a whole: it holds staff and role management, and an expired hospital adding
#: users is exactly what read-only is meant to stop. Only signing in and out and the
#: password flow are named here.
ALWAYS_ALLOWED_VIEWS = {
    "accounts:login",
    "accounts:logout",
    "accounts:password_change",
    "accounts:password_change_done",
    "accounts:password_reset",
    "accounts:password_reset_done",
    "accounts:password_reset_confirm",
    "accounts:password_reset_complete",
    "accounts:profile",
    "accounts:toggle_theme_mode",
}

#: Paths outside any namespace that must stay reachable.
ALWAYS_ALLOWED_PATHS = {"/healthz"}

SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


class SubscriptionGateMiddleware:
    """Enforces the access state on every hospital-facing request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated or getattr(user, "is_platform_staff", False):
            return None

        tenant = getattr(request, "tenant", None)
        if tenant is None:
            return None

        if request.path in ALWAYS_ALLOWED_PATHS:
            return None
        match = request.resolver_match
        namespace = (match.namespace if match else "") or ""
        if namespace.split(":")[0] in ALWAYS_ALLOWED_NAMESPACES:
            return None
        if match and match.view_name in ALWAYS_ALLOWED_VIEWS:
            return None

        if tenant.is_locked:
            return redirect(reverse("subscription:locked"))

        if tenant.is_read_only and request.method not in SAFE_METHODS:
            if not allows_writing():
                messages.error(
                    request,
                    _(
                        "This copy of the system has no licence in force, so records are read-only. "
                        "Ask whoever runs the server to install a licence key."
                    ),
                )
                return redirect(reverse("core:dashboard"))
            messages.error(
                request,
                _(
                    "This hospital's subscription has expired, so records are read-only. "
                    "Renew to start recording again."
                ),
            )
            # Only an administrator can act on this. Sending a nurse to a billing page
            # she has no permission to open would turn an explanation into a 403.
            if user.has_perm("subscriptions.view_platforminvoice"):
                return redirect(reverse("subscription:overview"))
            return redirect(reverse("core:dashboard"))

        return None
