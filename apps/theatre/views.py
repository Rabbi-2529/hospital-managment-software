"""The theatre diary and one operation's page."""

from datetime import date, timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardPermissionMixin

from . import services
from .forms import BookingForm, ConsentPickForm, ItemForm, NoteForm, RequestForm
from .models import ChecklistItem, OperationNote, Stage, Surgery, SurgeryItem, SurgeryStatus, Urgency


def _page(request, template, context, status=200):
    crumbs = [{"label": _("Theatre"), "url": reverse("theatre:diary")}, {"label": context["page_title"]}]
    return render(
        request, template, {"breadcrumbs": crumbs, "active_menu": "theatre", **context}, status=status
    )


class DiaryView(DashboardPermissionMixin, View):
    """The day as a timeline, a row to a theatre, and who is waiting for a time."""

    permission_required = "theatre.view_surgery"

    def get(self, request):
        try:
            day = date.fromisoformat(request.GET.get("day") or "")
        except ValueError:
            day = timezone.localdate()
        waiting = Surgery.objects.filter(status=SurgeryStatus.REQUESTED)
        if request.branch is not None:
            waiting = waiting.filter(branch=request.branch)
        order = {Urgency.EMERGENCY: 0, Urgency.URGENT: 1, Urgency.ELECTIVE: 2}
        waiting = sorted(
            waiting.select_related("patient", "procedure", "surgeon__user"),
            key=lambda s: (order[s.urgency], s.created_at),
        )
        return _page(
            request,
            "theatre/diary.html",
            {
                "plan": services.day_plan(request.branch, day),
                "day": day,
                "before": day - timedelta(days=1),
                "after": day + timedelta(days=1),
                "is_today": day == timezone.localdate(),
                "waiting": waiting,
                "can_book": request.user.has_perm("theatre.book_surgery"),
                "can_add": request.user.has_perm("theatre.add_surgery"),
                "page_title": _("Theatre diary"),
                "active_menu": "theatre_diary",
                "breadcrumbs": [],
            },
        )


class SurgeryTable(ServerSideDataTableView):
    model = Surgery
    permission_required = "theatre.view_surgery"
    export_filename = "operations"
    default_order = ("-starts_at", "-pk")
    columns = [
        DataTableColumn("number", title="No."),
        DataTableColumn("starts_at", title="Starts"),
        DataTableColumn("patient", field="patient__full_name", title="Patient"),
        DataTableColumn("mrn", field="patient__mrn", title="MRN"),
        DataTableColumn("procedure", field="procedure__name", title="Operation", render=lambda o, v: o.title),
        DataTableColumn(
            "surgeon",
            field="surgeon__user__full_name",
            title="Surgeon",
            render=lambda o, v: o.surgeon.display_name,
        ),
        DataTableColumn("theatre", field="theatre__name", title="Theatre"),
        DataTableColumn(
            "status",
            title="Status",
            searchable=False,
            render=lambda o, v: {"label": o.get_status_display(), "css": o.status_class},
        ),
        DataTableColumn(
            "actions",
            searchable=False,
            orderable=False,
            title="",
            render=lambda o, v: reverse("theatre:detail", kwargs={"pk": o.pk}),
        ),
    ]

    def get_base_queryset(self):
        rows = Surgery.objects.select_related("patient", "procedure", "surgeon__user", "theatre")
        status = self.request.GET.get("status")
        return rows.filter(status=status) if status in SurgeryStatus.values else rows


class SurgeryListView(DashboardPermissionMixin, View):
    permission_required = "theatre.view_surgery"

    def get(self, request):
        return _page(
            request,
            "theatre/list.html",
            {
                "page_title": _("Operations"),
                "active_menu": "theatre_list",
                "statuses": SurgeryStatus.choices,
            },
        )


class RequestView(DashboardPermissionMixin, View):
    permission_required = "theatre.add_surgery"

    def respond(self, request, form, status=200):
        return _page(
            request,
            "theatre/request.html",
            {"form": form, "page_title": _("Ask for an operation"), "active_menu": "theatre_diary"},
            status,
        )

    def get(self, request):
        initial = {"patient": request.GET.get("patient"), "urgency": request.GET.get("urgency")}
        initial = {key: value for key, value in initial.items() if value}
        return self.respond(request, RequestForm(initial=initial, tenant=request.tenant, user=request.user))

    def post(self, request):
        form = RequestForm(request.POST, tenant=request.tenant, user=request.user)
        if form.is_valid():
            data = form.cleaned_data
            try:
                surgery = services.request_surgery(
                    tenant=request.tenant,
                    branch=request.branch or data["surgeon"].branch_of_record(),
                    actor=request.user,
                    **data,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("%(number)s is waiting for a time.") % {"number": surgery.number})
                return redirect("theatre:detail", pk=surgery.pk)
        return self.respond(request, form, 400)


# ------------------------------------------------------------------ one operation


def _surgery(pk):
    return get_object_or_404(
        Surgery.objects.select_related(
            "patient", "procedure__service", "surgeon__user", "theatre", "admission", "consent", "branch"
        ),
        pk=pk,
    )


def _steps(surgery, done):
    """Where it has got to, as the strip across the top of the page."""
    consent = surgery.consent_id is not None or bool(surgery.consent_waiver)
    note = getattr(surgery, "note", None)
    return [
        (_("Booked"), surgery.starts_at is not None),
        (_("Consent"), consent),
        (_("Ward checks"), Stage.PRE_OP in done),
        (_("Sign in"), Stage.SIGN_IN in done),
        (_("In theatre"), surgery.started_at is not None),
        (_("Time out"), Stage.TIME_OUT in done),
        (_("Sign out"), Stage.SIGN_OUT in done),
        (_("Finished"), surgery.status == SurgeryStatus.DONE),
        (_("Note signed"), bool(note and note.is_signed)),
    ]


def show(request, surgery, **bound):
    """The whole operation on one page. `bound` carries a refused form back as typed."""
    user = request.user
    checks = {check.stage: check for check in surgery.checks.select_related("checked_by")}
    due = services.next_stage(surgery)
    can_run = user.has_perm("theatre.run_surgery")
    started = surgery.status in (SurgeryStatus.IN_THEATRE, SurgeryStatus.DONE)
    team = list(surgery.team.select_related("person"))
    context = {
        "surgery": surgery,
        "patient": surgery.patient,
        "allergies": list(surgery.patient.allergies.all()),
        "steps": _steps(surgery, checks) if surgery.status != SurgeryStatus.CANCELLED else [],
        "checks": [checks[stage] for stage in Stage.values if stage in checks],
        "team": team,
        "due": due,
        "due_label": Stage(due).label if due else "",
        "due_items": list(ChecklistItem.objects.active().filter(stage=due)) if due else [],
        "can_skip_ward": due == Stage.PRE_OP and surgery.urgency == Urgency.EMERGENCY,
        "sign_in_items": list(ChecklistItem.objects.active().filter(stage=Stage.SIGN_IN)),
        "ready": surgery.status == SurgeryStatus.BOOKED and Stage.SIGN_IN in checks,
        "can_finish": surgery.status == SurgeryStatus.IN_THEATRE and due is None,
        "can_book": user.has_perm("theatre.book_surgery")
        and surgery.status in (SurgeryStatus.REQUESTED, SurgeryStatus.BOOKED),
        "can_run": can_run,
        "can_consent": can_run and surgery.status in (SurgeryStatus.REQUESTED, SurgeryStatus.BOOKED),
        "items": list(
            surgery.items.select_related("medicine", "batch", "used_by").prefetch_related("put_back")
        ),
        "can_use": can_run and started and not surgery.admission.is_bill_closed,
        "note": OperationNote.objects.filter(surgery=surgery).first(),
        "can_write": user.has_perm("theatre.change_operationnote"),
        "page_title": surgery.title,
        "active_menu": "theatre_list",
        **bound,
    }
    if context["can_consent"]:
        context.setdefault("consent_form", ConsentPickForm(surgery=surgery, tenant=request.tenant))
    if context["can_use"]:
        context.setdefault("item_form", ItemForm(branch=surgery.branch, tenant=request.tenant))
    if context["note"] is not None and not context["note"].is_signed and context["can_write"]:
        context.setdefault("note_form", NoteForm(instance=context["note"], tenant=request.tenant))
    return _page(request, "theatre/detail.html", context, 400 if bound else 200)


class SurgeryView(DashboardPermissionMixin, View):
    permission_required = "theatre.view_surgery"

    def get(self, request, pk):
        return show(request, _surgery(pk))


class _ActView(DashboardPermissionMixin, View):
    """One button on the page. A refusal is shown and nothing changes."""

    permission_required = "theatre.run_surgery"

    def act(self, request, surgery, **kwargs):
        raise NotImplementedError

    def get(self, request, pk, **kwargs):
        return redirect("theatre:detail", pk=pk)

    def post(self, request, pk, **kwargs):
        try:
            said = self.act(request, _surgery(pk), **kwargs)
        except ValidationError as exc:
            for message in exc.messages:
                messages.error(request, message)
        else:
            messages.success(request, said)
        return redirect("theatre:detail", pk=pk)


class BookView(DashboardPermissionMixin, View):
    permission_required = "theatre.book_surgery"

    def respond(self, request, surgery, form, status=200):
        title = _("Move the operation") if surgery.starts_at else _("Book a theatre")
        return _page(
            request,
            "theatre/book.html",
            {"surgery": surgery, "form": form, "page_title": title, "active_menu": "theatre_diary"},
            status,
        )

    def get(self, request, pk):
        surgery = _surgery(pk)
        if surgery.status not in (SurgeryStatus.REQUESTED, SurgeryStatus.BOOKED):
            raise Http404
        initial = {
            "theatre": request.GET.get("theatre") or surgery.theatre_id,
            "starts_at": request.GET.get("at") or surgery.starts_at,
            "minutes": surgery.procedure.minutes,
        }
        if surgery.starts_at:
            initial["minutes"] = int((surgery.ends_at - surgery.starts_at) / timedelta(minutes=1))
        for member in surgery.team.all():
            initial.setdefault(member.role, []).append(member.person_id)
        return self.respond(
            request, surgery, BookingForm(initial=initial, surgery=surgery, tenant=request.tenant)
        )

    def post(self, request, pk):
        surgery = _surgery(pk)
        form = BookingForm(request.POST, surgery=surgery, tenant=request.tenant)
        if form.is_valid():
            data = form.cleaned_data
            try:
                surgery = services.book(
                    surgery,
                    theatre=data["theatre"],
                    starts_at=data["starts_at"],
                    minutes=data["minutes"],
                    team=form.team(),
                    actor=request.user,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                when = timezone.localtime(surgery.starts_at)
                messages.success(
                    request,
                    _("Booked: %(theatre)s, %(when)s.")
                    % {"theatre": surgery.theatre, "when": f"{when:%d %b %Y, %H:%M}"},
                )
                return redirect("theatre:detail", pk=pk)
        return self.respond(request, surgery, form, 400)


class PutOffView(_ActView):
    permission_required = "theatre.book_surgery"

    def act(self, request, surgery):
        cancel = "cancel" in request.POST
        services.put_off(surgery, reason=request.POST.get("reason", ""), cancel=cancel, actor=request.user)
        return _("Cancelled.") if cancel else _("Back on the waiting list. The theatre is free.")


class ConsentView(DashboardPermissionMixin, View):
    permission_required = "theatre.run_surgery"

    def post(self, request, pk):
        surgery = _surgery(pk)
        form = ConsentPickForm(request.POST, surgery=surgery, tenant=request.tenant)
        if form.is_valid():
            try:
                services.attach_consent(surgery, actor=request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("Consent recorded."))
                return redirect("theatre:detail", pk=pk)
        return show(request, surgery, consent_form=form)


class CheckView(_ActView):
    def act(self, request, surgery):
        stage = request.POST.get("stage")
        if stage not in Stage.values:
            raise Http404
        ticked = [pk for pk in request.POST.getlist("item") if pk.isdigit()]
        services.record_check(
            surgery, stage, ticked=ticked, note=request.POST.get("note", ""), actor=request.user
        )
        return _("%(stage)s: done.") % {"stage": Stage(stage).label}


class MoveView(_ActView):
    """Into theatre, and out of it."""

    def act(self, request, surgery):
        if "start" in request.POST:
            services.start(surgery, actor=request.user)
            return _("Operation started.")
        services.finish(surgery, actor=request.user)
        return _("Operation finished. The surgeon writes the note now.")


class ItemView(DashboardPermissionMixin, View):
    permission_required = "theatre.run_surgery"

    def post(self, request, pk):
        surgery = _surgery(pk)
        form = ItemForm(request.POST, branch=surgery.branch, tenant=request.tenant)
        if form.is_valid():
            try:
                services.use_item(surgery, actor=request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("Taken from the store."))
                return redirect("theatre:detail", pk=pk)
        return show(request, surgery, item_form=form)


class ItemBackView(_ActView):
    def act(self, request, surgery, item_pk):
        item = get_object_or_404(SurgeryItem, pk=item_pk, surgery=surgery)
        typed = request.POST.get("quantity") or ""
        services.put_item_back(item, quantity=int(typed) if typed.isdigit() else 0, actor=request.user)
        return _("Back on the shelf.")


class NoteView(DashboardPermissionMixin, View):
    permission_required = "theatre.change_operationnote"

    def post(self, request, pk):
        surgery = _surgery(pk)
        note = get_object_or_404(OperationNote, surgery=surgery)
        if note.is_signed:
            raise PermissionDenied("The note is signed.")
        form = NoteForm(request.POST, instance=note, tenant=request.tenant)
        if form.is_valid():
            try:
                services.save_note(surgery, actor=request.user, **form.cleaned_data)
                if "sign" in request.POST:
                    doctor = getattr(request.user, "doctor", None)
                    services.sign_note(surgery, doctor=doctor, actor=request.user)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                said = (
                    _("Signed. The orders are on the ward file.") if "sign" in request.POST else _("Saved.")
                )
                messages.success(request, said)
                return redirect("theatre:detail", pk=pk)
        return show(request, _surgery(pk), note_form=form)


class NotePrintView(DashboardPermissionMixin, TemplateView):
    template_name = "theatre/print/note.html"
    permission_required = "theatre.view_operationnote"

    def get_context_data(self, **kwargs):
        surgery = _surgery(self.kwargs["pk"])
        return {
            **super().get_context_data(**kwargs),
            "surgery": surgery,
            "patient": surgery.patient,
            "team": list(surgery.team.select_related("person")),
            "implants": list(
                surgery.items.filter(is_implant=True, quantity__gt=0).select_related("medicine")
            ),
            "note": get_object_or_404(OperationNote, surgery=surgery),
            "page_title": surgery.number,
        }
