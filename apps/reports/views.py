from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from apps.audit import capture
from apps.core.pages import EditPage, FormPage, SectionMixin

from . import export, sending
from .forms import FilterForm, ScheduleForm
from .kit import REPORTS, Filters, reports_for
from .models import ReportSchedule
from .periods import DEFAULT, resolve


class ReportsMixin(SectionMixin):
    """Anybody who may open at least one report. Which ones is asked report by report."""

    permission_required = ()
    section = (_("Reports"), "reports:home")
    active_menu = "reports"

    def has_permission(self):
        return bool(reports_for(self.request.user))


class HomeView(ReportsMixin, View):
    page_title = _("Report centre")

    def get(self, request):
        return self.page(
            "reports/home.html",
            {
                "groups": reports_for(request.user),
                "schedules": self.schedules(),
                "breadcrumbs": [{"label": self.page_title}],
            },
        )

    def schedules(self):
        """Only the ones for reports they may see. A list of the others would say who gets what."""
        rows = ReportSchedule.objects.prefetch_related("people", "deliveries").select_related("branch")
        found = []
        for row in rows:
            if row.definition is not None and row.definition.allows(self.request.user):
                row.last = next(iter(row.deliveries.all()), None)
                found.append(row)
        return found


class ReportView(ReportsMixin, View):
    """One report: on the screen, on paper, or as a file. All from the same sheet."""

    def has_permission(self):
        self.report = REPORTS.get(self.kwargs["key"])
        if self.report is None:
            raise Http404
        return self.report.allows(self.request.user)

    def filters(self):
        """(form, filters). Anything in the address that makes no sense is left out."""
        given = self.request.GET
        self.form = FilterForm(given or None, report=self.report, tenant=self.request.tenant)
        data = {}
        if self.form.is_bound:
            self.form.is_valid()
            data = self.form.cleaned_data
        period = resolve(given.get("preset") or DEFAULT, given.get("start"), given.get("end"))
        if given.get("start") and not given.get("preset"):
            period = resolve("custom", given.get("start"), given.get("end"))
        return Filters(period, data.get("branch"), data.get("department"), data.get("doctor"))

    def get(self, request, key):
        report, filters = self.report, self.filters()
        sheet = report.run(filters)
        lines = sending.describe(filters, report.has_period)
        kind = request.GET.get("as")
        if kind in export.TYPES:
            data = export.make(kind, sheet, report.title, [request.tenant.name, *lines])
            capture.took(request, f"report.{report.key}", f"{report.title} ({kind})", request.tenant)
            response = HttpResponse(data, content_type=export.TYPES[kind])
            name = sending.file_name(report, filters, kind)
            response["Content-Disposition"] = f'attachment; filename="{name}"'
            return response
        carried = request.GET.copy()
        carried.pop("as", None)
        context = {
            "report": report,
            "sheet": sheet,
            "rows": [sheet.cells(row) for row in sheet.rows],
            "total": sheet.cells(sheet.total) if sheet.total else [],
            "filters": filters,
            "lines": lines,
            "page_title": report.title,
            "now": timezone.localtime(),
        }
        if kind == "print":
            return self.page("reports/print/report.html", context)
        if not self.form.is_bound:
            shown = FilterForm(
                report=report,
                tenant=request.tenant,
                initial={"preset": DEFAULT, "start": filters.period.start, "end": filters.period.end},
            )
        else:
            shown = self.form
        context |= {
            "form": shown,
            "chart": sheet.chart.as_json() if sheet.chart and any(sheet.chart.values) else None,
            "files": [
                (label, f"?{urlencode([*carried.items(), ('as', name)])}")
                for label, name in (("Excel", "xlsx"), ("CSV", "csv"), (_("Print or PDF"), "print"))
            ],
            "can_schedule": request.user.has_perm("reports.add_reportschedule"),
        }
        return self.page("reports/report.html", context)


class ScheduleAddView(ReportsMixin, FormPage):
    form_class = ScheduleForm
    page_title = _("Send a report by email")
    done = _("It will be sent from now on.")
    intro = _(
        "It covers whole days only: yesterday, the last seven days, or last month. It goes out early in the "
        "morning."
    )

    def has_permission(self):
        return super().has_permission() and self.request.user.has_perm("reports.add_reportschedule")

    def initial(self):
        return {
            "report": self.request.GET.get("report"),
            "people": [self.request.user.pk],
            "often": "daily",
            "weekday": 6,
        }

    def save(self, form):
        return form.save()

    def after(self, made):
        return redirect("reports:home")


class ScheduleView(ReportsMixin, EditPage):
    form_class = ScheduleForm
    template = "reports/schedule.html"
    page_title = _("Scheduled report")

    def has_permission(self):
        self.schedule = get_object_or_404(ReportSchedule, pk=self.kwargs["pk"])
        report = self.schedule.definition
        allowed = report.allows(self.request.user) if report else True
        return allowed and self.request.user.has_perm("reports.change_reportschedule")

    def row(self):
        return self.schedule

    def extra(self):
        return {"schedule": self.schedule, "deliveries": self.schedule.deliveries.all()[:20]}

    def after(self, made):
        return redirect("reports:home")

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "delete":
            if not request.user.has_perm("reports.delete_reportschedule"):
                raise PermissionDenied
            self.schedule.delete()
            messages.success(request, _("It will not be sent any more."))
            return redirect("reports:home")
        if action == "send":
            sent = sending.send(self.schedule, timezone.localdate())
            if sent.sent_to:
                messages.success(request, _("Sent to %(who)s.") % {"who": sent.sent_to})
            if sent.error:
                messages.error(request, sent.error)
            return redirect(reverse("reports:schedule", args=[self.schedule.pk]))
        return super().post(request, *args, **kwargs)
