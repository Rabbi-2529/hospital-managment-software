from collections import Counter
from datetime import datetime, time, timedelta

from django.db import connection
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.generic import TemplateView

from apps.accounts.models import LoginActivity

from .mixins import DashboardMixin
from .navigation import build_menu


@never_cache
def healthz(request):
    """Liveness probe for the load balancer: app booted and the database answers."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:  # pragma: no cover - only on a broken database
        return JsonResponse({"status": "error", "database": "unreachable"}, status=503)
    return JsonResponse({"status": "ok", "database": "ok"})


def home(request):
    """ "/" means something different to each kind of visitor.

    Hospital staff get their dashboard, platform staff get the console, and anyone else
    -- including a stranger who has never heard of this installation -- gets the
    marketing page, which is what Phase 5 put there.
    """
    if request.user.is_authenticated:
        if getattr(request, "tenant", None) is not None:
            return redirect("core:dashboard")
        if request.user.is_platform_staff:
            return redirect("platform:home")
    return redirect("public:home")


class DashboardView(DashboardMixin, TemplateView):
    """The hospital's landing screen.

    Everybody gets the figures they could open the page for. Somebody with no charts to
    look at gets the way to their own work instead, and who signed in, and when, is for
    whoever looks after the accounts.
    """

    template_name = "dashboard/index.html"
    page_title = _("Dashboard")
    active_menu = "dashboard"

    def get_context_data(self, **kwargs):
        from apps.reports import panels

        context, user = super().get_context_data(**kwargs), self.request.user
        branch = self.request.branch
        from apps.hrm.timekeeping import clock_card

        context |= {"tiles": panels.tiles(user, branch), "charts": panels.charts(user, branch)}
        context["clock"] = clock_card(user)
        if user.has_perm("accounts.view_user"):
            context |= self.sign_ins()
        else:
            context["shortcuts"] = [group for group in build_menu(user) if group.get("children")]
        return context

    def sign_ins(self):
        tenant = self.request.tenant
        activity = LoginActivity.for_tenant(tenant).select_related("user")
        today = timezone.localdate()
        days = [today - timedelta(days=n) for n in range(6, -1, -1)]
        start = timezone.make_aware(datetime.combine(days[0], time.min))
        good = activity.filter(result=LoginActivity.Result.SUCCESS, created_at__gte=start)
        per_day = Counter(timezone.localdate(when) for when in good.values_list("created_at", flat=True))
        return {
            "sign_in_chart": {
                "kind": "line",
                "label": str(_("Sign-ins")),
                "labels": [date_format(day, "D j") for day in days],
                "values": [per_day[day] for day in days],
            },
            "recent_logins": activity[:8],
        }


def bad_request(request, exception=None):
    return render(request, "errors/400.html", status=400)


def permission_denied(request, exception=None):
    """A 403. When it is the plan that leaves the page out, and not the person's role, say so:
    asking the administrator for a role would not help."""
    from apps.subscriptions.features import NAMESPACE_APPS, app_included

    tenant, match = getattr(request, "tenant", None), getattr(request, "resolver_match", None)
    outside_plan = getattr(request, "outside_plan", False)
    if not outside_plan and tenant is not None and match is not None and match.app_name:
        outside_plan = not app_included(tenant, NAMESPACE_APPS.get(match.app_name, match.app_name))
    return render(request, "errors/403.html", {"outside_plan": outside_plan}, status=403)


def page_not_found(request, exception=None):
    return render(request, "errors/404.html", status=404)


def server_error(request):
    if request.path.startswith("/api/"):  # a program is calling, and cannot read a page
        said = {"code": "our_fault", "message": "Something broke on our side. It has been written down."}
        return JsonResponse({"error": said}, status=500)
    return render(request, "errors/500.html", status=500)


class GetAppView(DashboardMixin, TemplateView):
    """The apps, for everybody signed in to a hospital: what the platform's owner has put up in
    the console's Apps to download, and installing the site itself from the browser, which
    needs nothing put up at all."""

    template_name = "core/get_app.html"
    page_title = _("Get the app")
    page_subtitle = _("The hospital system on your phone or computer, with its own icon.")
    active_menu = "get_app"

    def get_context_data(self, **kwargs):
        from django.urls import reverse

        from apps.platform.models import AppDownload, AppKind

        context = super().get_context_data(**kwargs)
        offered = AppDownload.offered()
        context["android"] = offered.get(AppKind.STAFF_ANDROID)
        context["computers"] = [
            (label, offered[kind])
            for kind, label in (
                (AppKind.STAFF_WINDOWS, "Windows"),
                (AppKind.STAFF_MAC, "macOS"),
                (AppKind.STAFF_LINUX, "Linux"),
            )
            if kind in offered
        ]
        context["patient_android"] = offered.get(AppKind.PATIENT_ANDROID)
        context["server"] = self.request.build_absolute_uri("/").rstrip("/")
        tenant = getattr(self.request, "tenant", None)
        if tenant is not None:
            context["portal"] = self.request.build_absolute_uri(reverse("portal:home", args=[tenant.slug]))
        return context


class GuideView(DashboardMixin, TemplateView):
    """How to run the system, for everybody signed in, written for the hospital's administrator.

    Each step says where it is in the menu, and links there only if the reader may open it.
    """

    template_name = "core/guide.html"
    page_title = _("Help & guide")
    page_subtitle = _("How to run the hospital on the system, step by step.")
    active_menu = "guide"

    def get_context_data(self, **kwargs):
        from django.utils.translation import gettext

        from .guide import GUIDE
        from .navigation import MENU

        context = super().get_context_data(**kwargs)
        where = {}
        for section in MENU:
            for child in section.get("children", []):
                where[child.get("key")] = f"{gettext(section['label'])} → {gettext(child['label'])}"
            if section.get("key"):
                where[section["key"]] = gettext(section["label"])
        mine = {}
        for section in build_menu(self.request.user):
            for item in section.get("children") or [section]:
                if item.get("key") and item.get("href"):
                    mine[item["key"]] = item["href"]
        context["chapters"] = [
            {
                **chapter,
                "title": gettext(chapter["title"]),
                "intro": gettext(chapter["intro"]),
                "steps": [
                    {"text": gettext(text), "where": where.get(key, ""), "href": mine.get(key)}
                    for text, key in chapter["steps"]
                ],
            }
            for chapter in GUIDE
        ]
        return context
