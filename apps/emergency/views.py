"""The board, one visit, the casualty register and the medico-legal case."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View

from apps.ambulance.models import Trip
from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardPermissionMixin
from apps.emr.forms import VitalsForm
from apps.emr.services import record_vitals
from apps.masters.models import Branch

from . import services
from .forms import ArrivalForm, CaseForm, LeaveForm, SeeForm, TriageForm, VisitDeathForm
from .models import LEVEL_HINTS, TARGET_MINUTES, Arrival, Disposition, EmergencyVisit, Level, MedicoLegalCase

VIEW = "emergency.view_emergencyvisit"


def _page(request, template, context, status=200):
    crumbs = [{"label": _("Emergency"), "url": reverse("emergency:board")}, {"label": context["page_title"]}]
    context = {"breadcrumbs": crumbs, "active_menu": "emergency_board", **context}
    return render(request, template, context, status=status)


class BoardView(DashboardPermissionMixin, View):
    permission_required = VIEW

    def get(self, request):
        return _page(
            request,
            "emergency/board.html",
            {
                **services.board(request.branch),
                "can_add": request.user.has_perm("emergency.add_emergencyvisit"),
                "page_title": _("Emergency"),
                "breadcrumbs": [],
            },
        )


class BoardNowView(DashboardPermissionMixin, View):
    """Just the rows, for the page to fetch while nobody is touching it."""

    permission_required = VIEW

    def get(self, request):
        return render(request, "emergency/_board.html", services.board(request.branch))


class ArriveView(DashboardPermissionMixin, View):
    permission_required = "emergency.add_emergencyvisit"

    def respond(self, request, form, status=200):
        return _page(
            request,
            "emergency/arrive.html",
            {"form": form, "sides": [form.left, form.right], "page_title": _("Somebody has arrived")},
            status,
        )

    def form(self, request, *args, **kwargs):
        may_triage = request.user.has_perm("emergency.triage_emergencyvisit")
        return ArrivalForm(*args, may_triage=may_triage, tenant=request.tenant, **kwargs)

    def get(self, request):
        start = {"patient": request.GET.get("patient")}
        trip = request.GET.get("trip", "")
        if trip.isdigit() and request.user.has_perm("ambulance.view_trip"):
            # Straight from the ambulance's own page, so nobody types the plate again.
            found = Trip.objects.filter(pk=trip).select_related("ambulance").first()
            if found is not None and found.ambulance_id:
                start |= {
                    "arrival": Arrival.AMBULANCE,
                    "ambulance_no": found.ambulance.plate,
                    "brought_by": found.caller,
                    "brought_by_phone": found.caller_phone,
                }
        return self.respond(request, self.form(request, initial=start))

    def post(self, request):
        form = self.form(request, request.POST)
        if form.is_valid():
            try:
                visit = services.arrive(
                    tenant=request.tenant,
                    branch=request.branch or Branch.objects.usable().first(),
                    actor=request.user,
                    **form.cleaned_data,
                )
            except ValidationError as exc:
                form.add_error(None, exc.messages)
            else:
                messages.success(
                    request,
                    _("%(name)s is on the board as %(number)s.")
                    % {"name": visit.patient.full_name, "number": visit.number},
                )
                return redirect("emergency:detail", pk=visit.pk)
        return self.respond(request, form, 400)


# ------------------------------------------------------------------- one visit


def _visit(pk):
    return get_object_or_404(
        EmergencyVisit.objects.select_related(
            "patient", "doctor__user", "branch", "admission", "consultation", "registered_by", "closed_by"
        ),
        pk=pk,
    )


def _case(visit):
    return MedicoLegalCase.objects.filter(visit=visit).first()


def show(request, visit, **bound):
    user = request.user
    forms = {"tenant": request.tenant}
    vitals = visit.patient.vitals.filter(taken_at__gte=visit.arrived_at).select_related("taken_by")
    if visit.left_at:
        vitals = vitals.filter(taken_at__lte=visit.left_at)
    can_change = user.has_perm("emergency.change_emergencyvisit") and visit.is_here
    context = {
        "visit": visit,
        "patient": visit.patient,
        "allergies": list(visit.patient.allergies.all()),
        "target": TARGET_MINUTES.get(visit.level),
        "levels": [(level, label, LEVEL_HINTS[level]) for level, label in Level.choices],
        "triages": list(visit.triages.select_related("triaged_by")),
        "readings": list(vitals.order_by("-taken_at")[:20]),
        "notes": list(visit.notes.select_related("written_by")),
        "case": _case(visit) if user.has_perm("emergency.view_medicolegalcase") else None,
        "can_change": can_change,
        "can_triage": user.has_perm("emergency.triage_emergencyvisit") and visit.is_here,
        "can_vitals": user.has_perm("emr.add_vitals") and visit.is_here,
        "can_write": user.has_perm("emr.add_consultation") and getattr(user, "doctor", None) is not None,
        "can_admit": user.has_perm("ipd.add_admission") and visit.is_here,
        "can_die": can_change and user.has_perm("ipd.add_deathrecord"),
        "vitals_form": VitalsForm(**forms),
        "see_form": SeeForm(user=user, **forms),
        "leave_form": LeaveForm(**forms),
        "page_title": visit.patient.full_name,
        "breadcrumbs": [
            {"label": _("Emergency"), "url": reverse("emergency:board")},
            {"label": visit.number},
        ],
        **bound,
    }
    return _page(request, "emergency/detail.html", context, 400 if bound else 200)


class VisitView(DashboardPermissionMixin, View):
    permission_required = VIEW

    def get(self, request, pk):
        return show(request, _visit(pk))


class _ActView(DashboardPermissionMixin, View):
    permission_required = "emergency.change_emergencyvisit"

    def act(self, request, visit):
        raise NotImplementedError

    def get(self, request, pk):
        return redirect("emergency:detail", pk=pk)

    def post(self, request, pk):
        try:
            said = self.act(request, _visit(pk))
        except ValidationError as exc:
            for message in exc.messages:
                messages.error(request, message)
        else:
            if not isinstance(said, str) and hasattr(said, "url"):
                return said
            messages.success(request, said)
        return redirect("emergency:detail", pk=pk)


class TriageView(_ActView):
    permission_required = "emergency.triage_emergencyvisit"

    def act(self, request, visit):
        form = TriageForm(request.POST)
        if not form.is_valid():
            raise services.EmergencyError(_("Choose a level from 1 to 5."))
        row = services.triage(visit, actor=request.user, **form.cleaned_data)
        return _("Level %(level)s.") % {"level": row.get_level_display()}


class PlaceView(_ActView):
    def act(self, request, visit):
        services.place(visit, place=request.POST.get("place", ""))
        return _("Saved.")


class SeeView(_ActView):
    """Take the patient, and open the clinical note when asked to."""

    def act(self, request, visit):
        form = SeeForm(request.POST, tenant=request.tenant, user=request.user)
        doctor = form.cleaned_data["doctor"] if form.is_valid() else None
        if "write" in request.POST:
            if not request.user.has_perm("emr.add_consultation"):
                raise PermissionDenied
            doctor = getattr(request.user, "doctor", None)
            note = services.write_consultation(visit, doctor=doctor, actor=request.user)
            return redirect("emr:edit", pk=note.pk)
        services.see(visit, doctor=doctor, actor=request.user)
        return _("%(name)s has them.") % {"name": doctor.display_name}


class VitalsView(DashboardPermissionMixin, View):
    permission_required = "emr.add_vitals"

    def post(self, request, pk):
        visit = _visit(pk)
        form = VitalsForm(request.POST, tenant=request.tenant)
        if not visit.is_here:
            messages.error(request, _("They have already left."))
            return redirect("emergency:detail", pk=pk)
        if form.is_valid():
            record_vitals(
                patient=visit.patient, tenant=request.tenant, actor=request.user, **form.cleaned_data
            )
            messages.success(request, _("Recorded."))
            return redirect("emergency:detail", pk=pk)
        return show(request, visit, vitals_form=form)


class NoteView(_ActView):
    def act(self, request, visit):
        services.add_note(visit, note=request.POST.get("note", ""), actor=request.user)
        return _("Saved.")


class LegalFlagView(_ActView):
    def act(self, request, visit):
        services.set_mlc(visit, is_mlc="on" in request.POST, actor=request.user)
        return _("Saved.")


class LeaveView(DashboardPermissionMixin, View):
    permission_required = "emergency.change_emergencyvisit"

    def post(self, request, pk):
        visit = _visit(pk)
        form = LeaveForm(request.POST, tenant=request.tenant)
        if form.is_valid():
            try:
                services.leave(visit, actor=request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc.messages)
            else:
                messages.success(request, _("%(name)s is off the board.") % {"name": visit.patient.full_name})
                return redirect("emergency:board")
        return show(request, visit, leave_form=form)


class DeathView(DashboardPermissionMixin, View):
    permission_required = "ipd.add_deathrecord"

    def respond(self, request, visit, form, status=200):
        return _page(
            request,
            "emergency/death.html",
            {"visit": visit, "form": form, "page_title": _("Record a death")},
            status,
        )

    def get(self, request, pk):
        form = VisitDeathForm(tenant=request.tenant, user=request.user)
        return self.respond(request, _visit(pk), form)

    def post(self, request, pk):
        visit = _visit(pk)
        form = VisitDeathForm(request.POST, tenant=request.tenant, user=request.user)
        if form.is_valid():
            try:
                record = services.record_visit_death(visit, actor=request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc.messages)
            else:
                messages.success(request, _("Recorded as %(number)s.") % {"number": record.number})
                return redirect("ipd:death_detail", pk=record.pk)
        return self.respond(request, visit, form, 400)


# ---------------------------------------------------------------- medico-legal


class CaseView(DashboardPermissionMixin, View):
    permission_required = "emergency.view_medicolegalcase"

    def respond(self, request, visit, case, form, status=200):
        return _page(
            request,
            "emergency/case.html",
            {
                "visit": visit,
                "case": case,
                "form": form,
                "page_title": case.number if case else _("Medico-legal case"),
                "active_menu": "emergency_cases",
            },
            status,
        )

    def _form(self, request, case, data=None):
        if not request.user.has_perm("emergency.change_medicolegalcase"):
            return None
        return CaseForm(data, instance=case or MedicoLegalCase(), tenant=request.tenant)

    def get(self, request, pk):
        visit = _visit(pk)
        case = _case(visit)
        return self.respond(request, visit, case, self._form(request, case))

    def post(self, request, pk):
        if not request.user.has_perm("emergency.change_medicolegalcase"):
            raise PermissionDenied
        visit = _visit(pk)
        form = self._form(request, _case(visit), request.POST)
        if form.is_valid():
            try:
                case = services.save_case(visit, actor=request.user, **form.cleaned_data)
                if "sign" in request.POST:
                    doctor = getattr(request.user, "doctor", None)
                    services.sign_case(case, doctor=doctor, actor=request.user)
            except ValidationError as exc:
                form.add_error(None, exc.messages)
            else:
                messages.success(request, _("Signed.") if "sign" in request.POST else _("Saved."))
                return redirect("emergency:case", pk=pk)
        return self.respond(request, visit, _case(visit), form, 400)


class CasePrintView(DashboardPermissionMixin, TemplateView):
    template_name = "emergency/print/case.html"
    permission_required = "emergency.view_medicolegalcase"

    def get_context_data(self, **kwargs):
        visit = _visit(self.kwargs["pk"])
        case = get_object_or_404(MedicoLegalCase, visit=visit)
        return {
            **super().get_context_data(**kwargs),
            "visit": visit,
            "patient": visit.patient,
            "case": case,
            "page_title": case.number,
        }


class CaseTable(ServerSideDataTableView):
    model = MedicoLegalCase
    permission_required = "emergency.view_medicolegalcase"
    export_filename = "medico-legal-register"
    default_order = ("-pk",)
    columns = [
        DataTableColumn("number", title="No."),
        DataTableColumn("arrived", field="visit__arrived_at", title="Arrived", searchable=False),
        DataTableColumn("patient", field="visit__patient__full_name", title="Name"),
        DataTableColumn("kind", title="Kind", render=lambda o, v: o.get_kind_display()),
        DataTableColumn("police_station", title="Police station"),
        DataTableColumn("diary_no", title="GD or case no."),
        DataTableColumn(
            "state",
            title="",
            orderable=False,
            searchable=False,
            render=lambda o, v: (
                {"label": _("Signed"), "css": "badge-success"}
                if o.is_signed
                else {"label": _("Not signed"), "css": "badge-warning"}
            ),
        ),
        DataTableColumn(
            "actions",
            searchable=False,
            orderable=False,
            title="",
            render=lambda o, v: reverse("emergency:case", kwargs={"pk": o.visit_id}),
        ),
    ]

    def get_base_queryset(self):
        return MedicoLegalCase.objects.select_related("visit__patient")


class CaseListView(DashboardPermissionMixin, View):
    permission_required = "emergency.view_medicolegalcase"

    def get(self, request):
        unwritten = EmergencyVisit.objects.filter(is_mlc=True, case__isnull=True).select_related("patient")
        return _page(
            request,
            "emergency/cases.html",
            {
                "unwritten": list(unwritten),
                "page_title": _("Medico-legal register"),
                "active_menu": "emergency_cases",
            },
        )


# ----------------------------------------------------------------- the register


class RegisterTable(ServerSideDataTableView):
    """Everybody who came, in the order they came. The casualty register."""

    model = EmergencyVisit
    permission_required = VIEW
    export_filename = "casualty-register"
    default_order = ("-arrived_at",)
    columns = [
        DataTableColumn("number", title="No."),
        DataTableColumn("arrived_at", title="Arrived"),
        DataTableColumn("patient", field="patient__full_name", title="Name"),
        DataTableColumn("mrn", field="patient__mrn", title="MRN"),
        DataTableColumn("arrival", title="Came by", render=lambda o, v: o.get_arrival_display()),
        DataTableColumn("brought_by", title="Brought by"),
        DataTableColumn("complaint", title="Complaint"),
        DataTableColumn("level", title="Level", searchable=False),
        DataTableColumn(
            "waited",
            title="Waited (min)",
            orderable=False,
            searchable=False,
            render=lambda o, v: o.waited,
        ),
        DataTableColumn(
            "doctor",
            field="doctor__user__full_name",
            title="Doctor",
            render=lambda o, v: o.doctor.display_name if o.doctor else "",
        ),
        DataTableColumn(
            "disposition",
            title="Outcome",
            searchable=False,
            render=lambda o, v: (
                {"label": o.get_disposition_display(), "css": "badge-muted"}
                if o.disposition
                else {"label": _("Still here"), "css": "badge-info"}
            ),
        ),
        DataTableColumn("left_at", title="Left", searchable=False),
        DataTableColumn(
            "actions",
            searchable=False,
            orderable=False,
            title="",
            render=lambda o, v: reverse("emergency:detail", kwargs={"pk": o.pk}),
        ),
    ]

    def get_base_queryset(self):
        rows = EmergencyVisit.objects.select_related("patient", "doctor__user")
        outcome = self.request.GET.get("outcome")
        if outcome == "here":
            rows = rows.here()
        elif outcome in Disposition.values:
            rows = rows.filter(disposition=outcome)
        for name, lookup in (("from", "arrived_at__date__gte"), ("to", "arrived_at__date__lte")):
            try:
                day = timezone.datetime.fromisoformat(self.request.GET.get(name) or "").date()
            except ValueError:
                continue
            rows = rows.filter(**{lookup: day})
        return rows


class RegisterView(DashboardPermissionMixin, View):
    permission_required = VIEW

    def get(self, request):
        return _page(
            request,
            "emergency/register.html",
            {
                "page_title": _("Casualty register"),
                "active_menu": "emergency_register",
                "outcomes": Disposition.choices,
            },
        )
