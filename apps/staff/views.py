"""Doctor profiles, clinic hours, time off and the duty roster."""

from datetime import timedelta

from django.contrib import messages
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardPermissionMixin
from apps.masters.models import Branch, Shift

from .forms import (
    AvailabilityForm,
    CommissionRuleForm,
    DoctorForm,
    LeaveForm,
    RosterBulkForm,
    RosterEntryForm,
)
from .models import Doctor, RosterEntry, Weekday

# ---------------------------------------------------------------- doctor list


class DoctorTable(ServerSideDataTableView):
    model = Doctor
    permission_required = "staff.view_doctor"
    export_filename = "doctors"
    default_order = ("user__full_name",)
    columns = [
        DataTableColumn("name", field="user__full_name", title="Name"),
        DataTableColumn("code", title="Code"),
        DataTableColumn("department", field="department__name", title="Department"),
        DataTableColumn(
            "specialities",
            searchable=False,
            orderable=False,
            title="Specialities",
            render=lambda o, v: o.speciality_names,
        ),
        DataTableColumn("registration_no", title="BMDC"),
        DataTableColumn("consultation_fee", title="Fee"),
        DataTableColumn(
            "sessions",
            searchable=False,
            orderable=False,
            title="Clinics",
            render=lambda o, v: o.session_count,
        ),
        DataTableColumn(
            "actions",
            searchable=False,
            orderable=False,
            title="",
            render=lambda o, v: reverse("staff:doctor_detail", kwargs={"pk": o.pk}),
        ),
    ]

    def get_base_queryset(self):
        queryset = (
            Doctor.objects.alive()
            .select_related("user", "department")
            .prefetch_related("specialities")
            .annotate(session_count=Count("availability", filter=Q(availability__is_active=True)))
        )
        if self.request.GET.get("department"):
            queryset = queryset.filter(department_id=self.request.GET["department"])
        if self.request.GET.get("bookable") == "1":
            queryset = queryset.filter(takes_appointments=True, is_active=True)
        return queryset


class DoctorListView(DashboardPermissionMixin, TemplateView):
    template_name = "staff/doctor_list.html"
    permission_required = "staff.view_doctor"
    page_title = _("Doctors")
    active_menu = "doctors"

    def get_context_data(self, **kwargs):
        from apps.masters.models import Department

        context = super().get_context_data(**kwargs)
        context["departments"] = list(Department.objects.active())
        context["can_add"] = self.request.user.has_perm("staff.add_doctor")
        return context


class DoctorDetailView(DashboardPermissionMixin, TemplateView):
    template_name = "staff/doctor_detail.html"
    permission_required = "staff.view_doctor"
    active_menu = "doctors"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        doctor = get_object_or_404(
            Doctor.objects.alive().select_related("user", "department", "designation"),
            pk=self.kwargs["pk"],
        )
        today = timezone.localdate()
        sessions = list(doctor.availability.select_related("branch").order_by("weekday", "starts_at"))
        by_day = {}
        for session in sessions:
            by_day.setdefault(session.weekday, []).append(session)

        context.update(
            {
                "doctor": doctor,
                "weekly": [
                    {"label": Weekday(day).label, "sessions": by_day.get(day, [])} for day in range(7)
                ],
                "leaves": list(doctor.leaves.filter(to_date__gte=today - timedelta(days=30))),
                "rules": list(doctor.commission_rules.select_related("service")),
                "availability_form": AvailabilityForm(
                    tenant=self.request.tenant, branch=self.request.branch, doctor=doctor
                ),
                "leave_form": LeaveForm(tenant=self.request.tenant),
                "rule_form": CommissionRuleForm(tenant=self.request.tenant),
                "can_change": self.request.user.has_perm("staff.change_doctor"),
                "can_see_money": self.request.user.has_perm("staff.view_commissionrule"),
                "page_title": doctor.display_name,
                "breadcrumbs": [
                    {"label": _("Doctors"), "url": reverse("staff:doctor_list")},
                    {"label": doctor.display_name},
                ],
            }
        )
        return context


class DoctorFormView(DashboardPermissionMixin, View):
    template_name = "staff/doctor_form.html"
    active_menu = "doctors"

    def get_permission_required(self):
        return ["staff.change_doctor"] if self.kwargs.get("pk") else ["staff.add_doctor"]

    def get_object(self):
        if self.kwargs.get("pk"):
            return get_object_or_404(Doctor.objects.alive(), pk=self.kwargs["pk"])
        return None

    def render_form(self, form, doctor):
        return render(
            self.request,
            self.template_name,
            {
                "form": form,
                "object": doctor,
                "active_menu": self.active_menu,
                "page_title": doctor.display_name if doctor else _("Add a doctor"),
                "breadcrumbs": [
                    {"label": _("Doctors"), "url": reverse("staff:doctor_list")},
                    {"label": _("Edit") if doctor else _("Add")},
                ],
            },
        )

    def get(self, request, **kwargs):
        doctor = self.get_object()
        return self.render_form(
            DoctorForm(instance=doctor, tenant=request.tenant, branch=request.branch), doctor
        )

    def post(self, request, **kwargs):
        doctor = self.get_object()
        form = DoctorForm(
            request.POST, request.FILES, instance=doctor, tenant=request.tenant, branch=request.branch
        )
        if not form.is_valid():
            return self.render_form(form, doctor)
        saved = form.save()
        messages.success(request, _("%(name)s saved.") % {"name": saved.display_name})
        return redirect("staff:doctor_detail", pk=saved.pk)


class DoctorDeleteView(DashboardPermissionMixin, View):
    permission_required = "staff.delete_doctor"

    def post(self, request, pk):
        doctor = get_object_or_404(Doctor.objects.alive(), pk=pk)
        # Soft delete: a doctor who has left still appears on last year's
        # prescriptions, and those have to keep naming somebody.
        doctor.delete()
        messages.success(request, _("%(name)s removed from the list.") % {"name": doctor.display_name})
        return redirect("staff:doctor_list")


# --------------------------------------------------- availability, leave, rules


class DoctorSubFormView(DashboardPermissionMixin, View):
    """Adds one clinic session, absence or commission rule to a doctor."""

    permission_required = "staff.change_doctor"
    FORMS = {
        "availability": (AvailabilityForm, "availability", _("Clinic hours added.")),
        "leave": (LeaveForm, "leaves", _("Time off recorded.")),
        "rule": (CommissionRuleForm, "commission_rules", _("Commission rule added.")),
    }

    def post(self, request, pk, kind):
        doctor = get_object_or_404(Doctor.objects.alive(), pk=pk)
        entry = self.FORMS.get(kind)
        if entry is None:
            raise Http404("No such doctor sub-form.")
        form_class, _relation, success = entry
        form = form_class(request.POST, tenant=request.tenant, branch=request.branch)
        if form.is_valid():
            row = form.save(commit=False)
            row.tenant = request.tenant
            row.doctor = doctor
            if hasattr(row, "recorded_by") and row.recorded_by_id is None:
                row.recorded_by = request.user
            try:
                row.full_clean(exclude=["tenant", "doctor"])
            except Exception as exc:  # ValidationError from the model's own clean()
                for message in getattr(exc, "messages", [str(exc)]):
                    messages.error(request, message)
                return redirect("staff:doctor_detail", pk=pk)
            row.save()
            messages.success(request, success)
        else:
            for field, errors in form.errors.items():
                messages.error(request, f"{field}: {errors[0]}")
        return redirect("staff:doctor_detail", pk=pk)


class DoctorSubDeleteView(DashboardPermissionMixin, View):
    permission_required = "staff.change_doctor"
    RELATIONS = {"availability": "availability", "leave": "leaves", "rule": "commission_rules"}

    def post(self, request, pk, kind, row_pk):
        doctor = get_object_or_404(Doctor.objects.alive(), pk=pk)
        relation = self.RELATIONS.get(kind)
        if relation is None:
            raise Http404("No such doctor sub-form.")
        get_object_or_404(getattr(doctor, relation), pk=row_pk).delete()
        messages.success(request, _("Removed."))
        return redirect("staff:doctor_detail", pk=pk)


# ----------------------------------------------------------------- the roster


class RosterView(DashboardPermissionMixin, TemplateView):
    template_name = "staff/roster.html"
    permission_required = "staff.view_rosterentry"
    page_title = _("Duty roster")
    active_menu = "roster"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            {
                "form": RosterEntryForm(tenant=self.request.tenant, branch=self.request.branch),
                "bulk_form": RosterBulkForm(tenant=self.request.tenant, branch=self.request.branch),
                "shifts": list(Shift.objects.active()),
                "branches": list(Branch.objects.usable()),
                "can_change": self.request.user.has_perm("staff.add_rosterentry"),
                "feed_url": reverse("staff:roster_feed"),
            }
        )
        return context


class RosterFeedView(DashboardPermissionMixin, View):
    """FullCalendar's event feed for the rota."""

    permission_required = "staff.view_rosterentry"

    def get(self, request):
        start = parse_day(request.GET.get("start")) or timezone.localdate()
        end = parse_day(request.GET.get("end")) or (start + timedelta(days=31))
        queryset = RosterEntry.objects.filter(on_date__gte=start, on_date__lte=end).select_related(
            "user", "shift", "department", "branch"
        )
        if request.GET.get("branch"):
            queryset = queryset.filter(branch_id=request.GET["branch"])

        return JsonResponse(
            [
                {
                    "id": entry.pk,
                    "title": f"{entry.user.full_name} - {entry.shift.name}",
                    "start": f"{entry.on_date.isoformat()}T{entry.shift.starts_at:%H:%M:%S}",
                    "end": f"{entry.on_date.isoformat()}T{entry.shift.ends_at:%H:%M:%S}",
                    "extendedProps": {
                        "person": entry.user.full_name,
                        "shift": entry.shift.name,
                        "department": entry.department.name if entry.department_id else "",
                        "branch": entry.branch.name,
                        "note": entry.note,
                        "deleteUrl": reverse("staff:roster_delete", kwargs={"pk": entry.pk}),
                    },
                }
                for entry in queryset
            ],
            safe=False,
        )


class RosterAddView(DashboardPermissionMixin, View):
    permission_required = "staff.add_rosterentry"

    def post(self, request):
        form = RosterEntryForm(request.POST, tenant=request.tenant, branch=request.branch)
        if form.is_valid():
            entry = form.save(commit=False)
            entry.tenant = request.tenant
            try:
                entry.save()
                messages.success(request, _("Added to the rota."))
            except Exception:
                messages.error(request, _("That person is already on that shift on that day."))
        else:
            for field, errors in form.errors.items():
                messages.error(request, f"{field}: {errors[0]}")
        return redirect("staff:roster")


class RosterBulkAddView(DashboardPermissionMixin, View):
    permission_required = "staff.add_rosterentry"

    def post(self, request):
        form = RosterBulkForm(request.POST, tenant=request.tenant, branch=request.branch)
        if not form.is_valid():
            for field, errors in form.errors.items():
                messages.error(request, f"{field}: {errors[0]}")
            return redirect("staff:roster")

        data = form.cleaned_data
        wanted = {int(d) for d in data["weekdays"]} if data["weekdays"] else set(range(7))
        made = skipped = 0
        day = data["from_date"]
        while day <= data["to_date"]:
            if day.weekday() in wanted:
                _entry, created = RosterEntry.objects.get_or_create(
                    tenant=request.tenant,
                    user=data["user"],
                    on_date=day,
                    shift=data["shift"],
                    defaults={"branch": data["branch"], "department": data["department"]},
                )
                made += created
                skipped += not created
            day += timedelta(days=1)

        messages.success(
            request,
            _("%(made)s day(s) added to the rota%(skipped)s.")
            % {"made": made, "skipped": _(", %(n)s already there") % {"n": skipped} if skipped else ""},
        )
        return redirect("staff:roster")


class RosterDeleteView(DashboardPermissionMixin, View):
    permission_required = "staff.delete_rosterentry"

    def post(self, request, pk):
        get_object_or_404(RosterEntry.objects.all(), pk=pk).delete()
        messages.success(request, _("Taken off the rota."))
        return redirect("staff:roster")


# --------------------------------------------------------------- the directory


class DoctorDirectoryView(DashboardPermissionMixin, TemplateView):
    """The profiles meant for the public site.

    Signed-in for now: serving them to the world needs the hospital's own hostname,
    which arrives with the patient portal in Phase 22. The content is the public
    profile the plan asks for -- only doctors marked `show_on_website` appear -- so
    when the portal lands it renders this data rather than needing new fields.
    """

    template_name = "staff/directory.html"
    permission_required = "staff.view_doctor"
    page_title = _("Find a doctor")
    active_menu = "directory"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        doctors = (
            Doctor.objects.bookable()
            .filter(show_on_website=True)
            .select_related("user", "department")
            .prefetch_related("specialities", "availability__branch")
        )
        term = (self.request.GET.get("q") or "").strip()
        if term:
            doctors = doctors.filter(
                Q(user__full_name__icontains=term)
                | Q(specialities__name__icontains=term)
                | Q(department__name__icontains=term)
            ).distinct()
        context["doctors"] = list(doctors)
        context["q"] = term
        return context


def parse_day(value):
    """FullCalendar sends ISO datetimes; we only ever want the date part."""
    if not value:
        return None
    try:
        return timezone.datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        return None
