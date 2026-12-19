"""Access control for the platform console.

Hospital screens use `DashboardMixin`, which *requires* a tenant. The console is the
opposite: it is for people with no hospital of their own, looking across all of them.
"""

from django.contrib.auth.mixins import AccessMixin, PermissionRequiredMixin
from django.core.exceptions import PermissionDenied

from apps.core.tenancy import bypass_tenant

from .navigation import build_console_menu


class PlatformStaffMixin(AccessMixin):
    """Only `is_platform_staff` gets in.

    A hospital's own administrator is powerful inside their hospital and must never
    reach this console, so the check is the flag, not a permission a role could grant.
    """

    page_title = ""
    page_subtitle = ""
    breadcrumbs: list = []
    active_menu = ""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not getattr(request.user, "is_platform_staff", False):
            raise PermissionDenied("The platform console is for platform staff only.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.setdefault("page_title", self.page_title)
        context.setdefault("page_subtitle", self.page_subtitle)
        context.setdefault("breadcrumbs", self.breadcrumbs)
        context.setdefault("active_menu", self.active_menu)
        context.setdefault("is_platform_console", True)
        context.setdefault("console_menu", build_console_menu(self.request.user, self.active_menu))
        return context


class PlatformPermissionMixin(PlatformStaffMixin, PermissionRequiredMixin):
    """Platform staff *and* a named permission, so console duties can be split."""


class ConsoleBypassMixin:
    """Runs the whole request with tenant scoping lifted.

    Wrapping individual queries turned out to be a trap: a view would load a row inside
    `bypass_tenant()` and then read something lazy off it -- a related set, an invoice
    balance -- after the block had closed, by which point scoping was back on and the
    answer was silently wrong. Holding the bypass for the request removes that whole
    class of mistake. It is safe only because this app is the console; the guard in
    tests/test_tenant_coverage.py keeps it that way.
    """

    def dispatch(self, request, *args, **kwargs):
        with bypass_tenant():
            response = super().dispatch(request, *args, **kwargs)
            # A TemplateResponse renders lazily, after the middleware chain -- which is
            # long after this block would have closed. The console's own invoice page
            # died on exactly that: the view loaded the invoice under the bypass and the
            # template then read its balance without one. Render while it still holds.
            if hasattr(response, "render") and callable(response.render):
                response.render()
            return response
