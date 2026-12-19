"""The imaging department's screens, from the request to the printed report."""

import io
from datetime import date, datetime, time, timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardPermissionMixin
from apps.core.tenancy import tenant_context
from apps.tenants.models import Tenant

from . import services
from .forms import ReportForm, ScheduleForm, StudyRequestForm
from .models import (
    TO_REPORT_STATUSES,
    FileKind,
    ImagingFile,
    ImagingReport,
    ImagingStudy,
    Machine,
    Modality,
    PregnancyCheck,
    StudyStatus,
    Urgency,
)

VIEW_PERM = "radiology.view_imagingstudy"
CHANGE_PERM = "radiology.change_imagingstudy"
REPORT_PERM = "radiology.report_imagingstudy"

WITH_PEOPLE = ("patient", "doctor__user", "procedure__modality", "machine", "branch")


def _study(pk):
    return get_object_or_404(ImagingStudy.objects.select_related(*WITH_PEOPLE), pk=pk)


class StudyActionView(DashboardPermissionMixin, View):
    """A button on the study page: do one thing, say how it went, come back."""

    permission_required = CHANGE_PERM
    done = ""

    def act(self, study, request):
        raise NotImplementedError

    def post(self, request, pk):
        study = _study(pk)
        try:
            self.act(study, request)
        except ValidationError as exc:
            for message in exc.messages:
                messages.error(request, message)
        else:
            messages.success(request, self.done)
        return redirect("radiology:detail", pk=pk)


# ------------------------------------------------------------------ the lists


class StudyTable(ServerSideDataTableView):
    model = ImagingStudy
    permission_required = VIEW_PERM
    export_filename = "imaging-studies"
    default_order = ("-ordered_at",)
    columns = [
        DataTableColumn("number", title="No."),
        DataTableColumn("ordered_at", title="Ordered"),
        DataTableColumn("patient", field="patient__full_name", title="Patient"),
        DataTableColumn("mrn", field="patient__mrn", title="MRN"),
        DataTableColumn("procedure", field="procedure__name", title="Procedure"),
        DataTableColumn("doctor", field="doctor__user__full_name", title="Referred by"),
        DataTableColumn(
            "status",
            title="Status",
            render=lambda o, v: {"label": o.get_status_display(), "css": o.status_class},
        ),
        DataTableColumn(
            "actions",
            searchable=False,
            orderable=False,
            title="",
            render=lambda o, v: reverse("radiology:detail", kwargs={"pk": o.pk}),
        ),
    ]

    def get_base_queryset(self):
        queryset = ImagingStudy.objects.select_related("patient", "doctor__user", "procedure")
        params = self.request.GET
        if params.get("status") in StudyStatus.values:
            queryset = queryset.filter(status=params["status"])
        if (params.get("modality") or "").isdigit():
            queryset = queryset.filter(procedure__modality_id=params["modality"])
        if params.get("overdue"):
            queryset = queryset.overdue()
        return queryset


class StudyListView(DashboardPermissionMixin, TemplateView):
    template_name = "radiology/list.html"
    permission_required = VIEW_PERM
    page_title = _("Imaging studies")
    active_menu = "imaging_studies"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            {
                "statuses": StudyStatus.choices,
                "modalities": list(Modality.objects.active()),
                "can_add": self.request.user.has_perm("radiology.add_imagingstudy"),
            }
        )
        return context


class WorklistView(DashboardPermissionMixin, TemplateView):
    """What is waiting, by the next thing that has to happen to it."""

    template_name = "radiology/worklist.html"
    permission_required = VIEW_PERM
    page_title = _("Imaging")
    active_menu = "imaging"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        base = ImagingStudy.objects.select_related(*WITH_PEOPLE)
        modality = self.request.GET.get("modality") or ""
        if modality.isdigit():
            base = base.filter(procedure__modality_id=modality)
        tomorrow = timezone.make_aware(
            datetime.combine(timezone.localdate() + timedelta(days=1), time.min),
            timezone.get_current_timezone(),
        )
        context.update(
            {
                "to_book": _urgent_first(base.filter(status=StudyStatus.ORDERED)),
                # Yesterday's no-shows belong here too: somebody has to rebook them.
                "booked": list(
                    base.filter(status=StudyStatus.SCHEDULED, scheduled_for__lt=tomorrow).order_by(
                        "scheduled_for"
                    )[:40]
                ),
                "on_machine": list(base.filter(status=StudyStatus.IN_PROGRESS).order_by("started_at")[:40]),
                "to_report": _urgent_first(base.to_report()),
                "overdue": list(base.overdue().order_by("due_at")[:20]),
                "modalities": list(Modality.objects.active()),
                "modality": modality,
                "today": tomorrow - timedelta(days=1),
                "can_add": self.request.user.has_perm("radiology.add_imagingstudy"),
                "reported_today": ImagingStudy.objects.reported()
                .filter(reported_at__date=timezone.localdate())
                .count(),
            }
        )
        return context


def _urgent_first(queryset, limit=40):
    """Urgency first, then whoever has waited longest.

    Sorted here, because the database would put "routine" before "stat" in the
    alphabet and after it in a hospital.
    """
    rank = {Urgency.STAT: 0, Urgency.URGENT: 1, Urgency.ROUTINE: 2}
    rows = list(queryset.order_by("ordered_at")[:200])
    return sorted(rows, key=lambda s: (rank.get(s.urgency, 3), s.ordered_at))[:limit]


class DiaryView(DashboardPermissionMixin, TemplateView):
    """One day, one column per machine: where is there a gap?"""

    template_name = "radiology/diary.html"
    permission_required = VIEW_PERM
    page_title = _("Machine diary")
    active_menu = "imaging_diary"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            day = date.fromisoformat(self.request.GET.get("day") or "")
        except ValueError:
            day = timezone.localdate()

        studies = (
            ImagingStudy.objects.select_related(*WITH_PEOPLE)
            .filter(scheduled_for__date=day)
            .exclude(status=StudyStatus.CANCELLED)
            .order_by("scheduled_for")
        )
        machines = Machine.objects.active().select_related("modality")
        branch = self.request.branch
        if branch is not None:
            studies, machines = studies.filter(branch=branch), machines.filter(branch=branch)

        by_machine = {}
        for study in studies:
            by_machine.setdefault(study.machine_id, []).append(study)
        columns = [{"machine": m, "studies": by_machine.pop(m.pk, [])} for m in machines]
        # Whatever is left has no machine yet, or is on one since switched off. Either
        # way somebody is coming in today and has to appear somewhere.
        loose = [study for rows in by_machine.values() for study in rows]
        context.update(
            {
                "day": day,
                "previous_day": day - timedelta(days=1),
                "next_day": day + timedelta(days=1),
                "columns": columns,
                "loose": sorted(loose, key=lambda s: s.scheduled_for),
            }
        )
        return context


# ----------------------------------------------------------------- the request


class StudyRequestView(DashboardPermissionMixin, View):
    template_name = "radiology/form.html"
    permission_required = "radiology.add_imagingstudy"

    def respond(self, request, form):
        return render(
            request,
            self.template_name,
            {
                "form": form,
                "active_menu": "imaging_studies",
                "page_title": _("Request imaging"),
                "breadcrumbs": [
                    {"label": _("Imaging"), "url": reverse("radiology:worklist")},
                    {"label": _("Request")},
                ],
            },
        )

    def get(self, request):
        initial = {"patient": request.GET["patient"]} if request.GET.get("patient") else {}
        return self.respond(
            request, StudyRequestForm(initial=initial, tenant=request.tenant, branch=request.branch)
        )

    def post(self, request):
        form = StudyRequestForm(request.POST, tenant=request.tenant, branch=request.branch)
        if not form.is_valid():
            return self.respond(request, form)
        try:
            studies = services.request_studies(tenant=request.tenant, actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.respond(request, form)

        messages.success(
            request, _("Requested: %(numbers)s.") % {"numbers": ", ".join(s.number for s in studies)}
        )
        if len(studies) == 1:
            return redirect("radiology:detail", pk=studies[0].pk)
        return redirect("radiology:worklist")


# ------------------------------------------------------------------- the study


class StudyDetailView(DashboardPermissionMixin, TemplateView):
    template_name = "radiology/detail.html"
    permission_required = VIEW_PERM
    active_menu = "imaging"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        study = _study(self.kwargs["pk"])
        user = self.request.user
        report = ImagingReport.objects.filter(study=study).first()
        can_report = user.has_perm(REPORT_PERM)
        # A draft is a thought in progress. Outside the reporting room it does not
        # exist -- not its words, and not that it was marked urgent either.
        visible = report if report and (report.is_signed or can_report) else None
        context.update(
            {
                "study": study,
                "report": visible,
                "addenda": list(visible.addenda.all()) if visible else [],
                "files": list(study.files.all()),
                "earlier": list(
                    ImagingStudy.objects.reported()
                    .filter(patient=study.patient)
                    .exclude(pk=study.pk)
                    .select_related("procedure")[:8]
                ),
                "allergies": list(study.patient.allergies.all()),
                "schedule_form": ScheduleForm(
                    study=study,
                    tenant=study.tenant,
                    initial={"when": study.scheduled_for, "machine": study.machine_id},
                ),
                "pregnancy_choices": [c for c in PregnancyCheck.choices if c[0]],
                "can_change": user.has_perm(CHANGE_PERM),
                "can_report": can_report,
                "to_report": study.status in TO_REPORT_STATUSES,
                "can_cancel": study.is_waiting or study.status == StudyStatus.IN_PROGRESS,
                "page_title": study.procedure.name,
                "breadcrumbs": [
                    {"label": _("Imaging"), "url": reverse("radiology:worklist")},
                    {"label": study.number},
                ],
            }
        )
        return context


class ScheduleView(StudyActionView):
    done = _("Booked.")

    def act(self, study, request):
        form = ScheduleForm(request.POST, study=study, tenant=study.tenant)
        if not form.is_valid():
            raise ValidationError([e for errors in form.errors.values() for e in errors])
        services.schedule(
            study,
            when=form.cleaned_data["when"],
            machine=form.cleaned_data["machine"],
            actor=request.user,
        )


class StartView(StudyActionView):
    done = _("Started.")

    def act(self, study, request):
        services.start(
            study,
            actor=request.user,
            pregnancy_check=request.POST.get("pregnancy_check", ""),
            safety_note=request.POST.get("safety_note", ""),
        )


class CompleteView(StudyActionView):
    done = _("Finished. It is now waiting for a report.")

    def act(self, study, request):
        services.complete(
            study,
            actor=request.user,
            contrast_given=request.POST.get("contrast_given", ""),
            technician_note=request.POST.get("technician_note", ""),
        )


class CancelView(StudyActionView):
    done = _("Cancelled.")

    def act(self, study, request):
        services.cancel(study, reason=request.POST.get("reason", ""), actor=request.user)


class AttachView(StudyActionView):
    permission_required = "radiology.add_imagingfile"
    done = _("Added to the study.")

    def act(self, study, request):
        services.attach(
            study,
            request.FILES.getlist("files"),
            actor=request.user,
            note=request.POST.get("note", ""),
        )


class FileView(DashboardPermissionMixin, View):
    """Hands back one file, to somebody who may see the study it belongs to.

    Through a view rather than a link to the media folder: a media URL asks nobody
    who they are, and this is a picture of the inside of a patient.
    """

    permission_required = VIEW_PERM

    def get(self, request, pk, file_pk):
        record = get_object_or_404(ImagingFile.objects.all(), pk=file_pk, study_id=pk)
        try:
            handle = record.file.open("rb")
        except FileNotFoundError as exc:
            raise Http404("That file is no longer on the server.") from exc
        response = FileResponse(
            handle,
            # A browser cannot draw DICOM, so it goes to the viewer on the desk.
            as_attachment=record.kind == FileKind.DICOM or bool(request.GET.get("download")),
            filename=record.original_name,
        )
        # What identify() found when it came in. The name it arrived under is what
        # the uploader typed, and a guess made from that could be "text/html".
        response["Content-Type"] = {
            ".jpg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
            ".bmp": "image/bmp",
            ".tif": "image/tiff",
            ".pdf": "application/pdf",
        }.get(f".{record.file.name.rsplit('.', 1)[-1]}", "application/dicom")
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "private, max-age=300"
        return response


# ------------------------------------------------------------------ the report


class ReportEditView(DashboardPermissionMixin, View):
    template_name = "radiology/report_form.html"
    permission_required = REPORT_PERM

    def respond(self, request, study, form):
        return render(
            request,
            self.template_name,
            {
                "study": study,
                "form": form,
                "files": list(study.files.all()),
                "templates": [
                    {
                        "id": t.pk,
                        "name": t.name,
                        "technique": t.technique,
                        "findings": t.findings,
                        "impression": t.impression,
                    }
                    for t in services.templates_for(study.procedure)
                ],
                "earlier": list(
                    ImagingStudy.objects.reported()
                    .filter(patient=study.patient)
                    .exclude(pk=study.pk)
                    .select_related("procedure", "report")[:5]
                ),
                "active_menu": "imaging",
                "page_title": _("Report: %(name)s") % {"name": study.procedure.name},
                "breadcrumbs": [
                    {"label": _("Imaging"), "url": reverse("radiology:worklist")},
                    {"label": study.number, "url": study.get_absolute_url()},
                    {"label": _("Report")},
                ],
            },
        )

    def get(self, request, pk):
        study = _study(pk)
        if study.status not in TO_REPORT_STATUSES:
            messages.info(request, _("There is nothing to report on that study right now."))
            return redirect("radiology:detail", pk=pk)
        report = ImagingReport.objects.filter(study=study).first()
        return self.respond(request, study, ReportForm(instance=report, tenant=study.tenant))

    def post(self, request, pk):
        study = _study(pk)
        form = ReportForm(request.POST, tenant=study.tenant)
        if not form.is_valid():
            return self.respond(request, study, form)
        try:
            services.save_report(study, actor=request.user, **form.cleaned_data)
            if "sign" in request.POST:
                services.sign_report(study, actor=request.user)
        except ValidationError as exc:
            # The draft is kept if it was saved; only the signature was refused.
            form.add_error(None, exc)
            return self.respond(request, study, form)

        messages.success(request, _("Report signed.") if "sign" in request.POST else _("Draft saved."))
        return redirect("radiology:detail", pk=pk)


class CriticalCallView(StudyActionView):
    permission_required = REPORT_PERM
    done = _("Recorded.")

    def act(self, study, request):
        services.record_critical_call(study, told_to=request.POST.get("told_to", ""), actor=request.user)


class AddendumView(StudyActionView):
    permission_required = REPORT_PERM
    done = _("Addendum added.")

    def act(self, study, request):
        services.add_addendum(study, text=request.POST.get("text", ""), actor=request.user)


def verify_url(study, request):
    return request.build_absolute_uri(
        reverse("radiology:verify", kwargs={"slug": study.tenant.slug, "token": study.verify_token})
    )


def report_sheet(study):
    return {
        "study": study,
        "report": study.report,
        "addenda": list(study.report.addenda.all()),
        "page_title": study.number,
    }


class ReportPrintView(DashboardPermissionMixin, TemplateView):
    template_name = "radiology/print/report.html"
    permission_required = VIEW_PERM

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        study = _study(self.kwargs["pk"])
        if not study.is_reported:
            raise Http404("That study has no signed report.")
        context.update(report_sheet(study))
        return context


class StudyQrView(DashboardPermissionMixin, View):
    """The verification code, drawn here so the token never goes to a QR service."""

    permission_required = VIEW_PERM

    def get(self, request, pk):
        import qrcode
        import qrcode.image.svg

        study = _study(pk)
        if not study.verify_token:
            raise Http404("That study has no verification code.")
        buffer = io.BytesIO()
        qrcode.make(
            verify_url(study, request), image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2
        ).save(buffer)
        return HttpResponse(buffer.getvalue(), content_type="image/svg+xml")


class PublicVerifyView(TemplateView):
    """Is this printed report real? Number, date and initials, and not a word of it."""

    template_name = "radiology/verify.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        study = None
        if len(self.kwargs["token"]) >= 16:
            tenant = Tenant.objects.filter(slug=self.kwargs["slug"], is_active=True).first()
            if tenant is not None:
                with tenant_context(tenant):
                    study = (
                        ImagingStudy.objects.reported()
                        .filter(verify_token=self.kwargs["token"])
                        .select_related("patient", "branch", "procedure")
                        .first()
                    )
        context["study"] = study
        context["initials"] = (
            " ".join(part[0].upper() for part in study.patient.full_name.split()) if study else ""
        )
        return context
