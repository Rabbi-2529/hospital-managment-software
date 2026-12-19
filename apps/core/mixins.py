"""View mixins shared by every dashboard screen."""

from django.contrib.auth.mixins import AccessMixin, LoginRequiredMixin, PermissionRequiredMixin
from django.core.exceptions import PermissionDenied


class TenantRequiredMixin(AccessMixin):
    """Rejects anyone with no active hospital -- platform staff included.

    Platform staff reach hospital data through `apps.platform`, never through these
    screens, so letting them land here would only show empty tables.
    """

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if getattr(request, "tenant", None) is None:
            raise PermissionDenied("This page belongs to a hospital account.")
        return super().dispatch(request, *args, **kwargs)


class DashboardMixin(LoginRequiredMixin, TenantRequiredMixin):
    """Signed in, inside a hospital, with page furniture.

    Set `page_title` and `breadcrumbs` on the view; the shell renders them.
    """

    page_title = ""
    page_subtitle = ""
    breadcrumbs: list = []
    active_menu = ""

    def get_breadcrumbs(self):
        return self.breadcrumbs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.setdefault("page_title", self.page_title)
        context.setdefault("page_subtitle", self.page_subtitle)
        context.setdefault("breadcrumbs", self.get_breadcrumbs())
        context.setdefault("active_menu", self.active_menu)
        return context


class DashboardPermissionMixin(DashboardMixin, PermissionRequiredMixin):
    """DashboardMixin plus a `permission_required` check.

    `raise_exception` is deliberately left at Django's default of False. That does not
    mean "no 403": AccessMixin raises PermissionDenied for anyone already signed in, and
    only redirects an anonymous visitor to the sign-in page -- which is what someone
    following a deep link into the dashboard should get, rather than a bare 403.

    `modules`, when set, also needs the hospital's plan to include one of them: for a
    page whose permission is its own app's but whose work is another's.
    """

    modules: tuple = ()

    def has_permission(self):
        tenant = getattr(self.request, "tenant", None)
        if self.modules and tenant is not None and not any(tenant.includes(key) for key in self.modules):
            self.request.outside_plan = True
            return False
        return super().has_permission()
