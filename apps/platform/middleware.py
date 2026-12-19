"""Impersonation: "view this hospital as its staff see it".

Kept out of `apps.core` on purpose -- core must not know the platform console exists.
This runs straight after `TenantMiddleware`, which has already set `request.tenant` to
the signed-in user's own hospital (None for platform staff); here that is replaced by
the hospital being viewed.

Two rules make this safe to hand to a support team:

1. **Read-only.** Every unsafe HTTP method is refused while impersonating, except
   stopping. Support can see exactly what the hospital sees and change nothing, so no
   clinical or financial record can ever be written by someone outside the hospital.
2. **Logged at both ends.** Starting writes an `ImpersonationSession`; stopping closes
   it. The hospital can read that list.
"""

from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext as _

from apps.core.tenancy import reset_current_tenant, set_current_tenant

SESSION_TENANT_KEY = "impersonate_tenant_id"
SESSION_LOG_KEY = "impersonate_log_id"

SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}

#: The one unsafe request allowed through: the way out.
STOP_URL_NAME = "platform:impersonate_stop"


class ImpersonationMiddleware:
    """Swaps in the viewed hospital, and keeps the session read-only."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        tenant = self._resolve(request)
        request.impersonated_tenant = tenant
        if tenant is None:
            return self.get_response(request)

        request.tenant = tenant
        token = set_current_tenant(tenant)
        try:
            return self.get_response(request)
        finally:
            reset_current_tenant(token)

    def _resolve(self, request):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated or not getattr(user, "is_platform_staff", False):
            return None
        tenant_id = request.session.get(SESSION_TENANT_KEY)
        if not tenant_id:
            return None

        from apps.tenants.models import Tenant

        tenant = Tenant.objects.filter(pk=tenant_id).first()
        if tenant is None:
            # The hospital was deleted while someone was looking at it.
            request.session.pop(SESSION_TENANT_KEY, None)
            request.session.pop(SESSION_LOG_KEY, None)
        return tenant

    def process_view(self, request, view_func, view_args, view_kwargs):
        if getattr(request, "impersonated_tenant", None) is None:
            return None
        if request.method in SAFE_METHODS:
            return None
        match = request.resolver_match
        if match and match.view_name == STOP_URL_NAME:
            return None

        messages.error(
            request,
            _("Viewing a hospital is read-only. Stop viewing before making any change."),
        )
        return redirect(request.META.get("HTTP_REFERER") or reverse("core:dashboard"))
