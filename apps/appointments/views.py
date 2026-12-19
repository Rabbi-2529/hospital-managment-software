"""Booking screens, the calendar, the OPD queue and the waiting-hall board."""

from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardPermissionMixin
from apps.masters.models import Branch, Department
from apps.patients.models import Patient
from apps.staff.models import Doctor
from apps.staff.views import parse_day

from . import services
from .forms import BookingForm, CancelForm, RescheduleForm, WaitingListForm
from .models import (
    WAITING_STATUSES,
    Appointment,
    AppointmentStatus,
    WaitingListEntry,
)
from .slots import day_summary, next_free_slots, slots_for

# ------------------------------------------------------------------- the list


class AppointmentTable(ServerSideDataTableView):
    model = Appointment
    permission_required = "appointments.view_appointment"
    export_filename = "appointments"
    default_order = ("-start_at",)
    columns = [
        DataTableColumn("start_at", title="When"),
        DataTableColumn("patient", field="patient__full_name", title="Patient"),
        DataTableColumn("mrn", field="patient__mrn", title="MRN"),
        DataTableColumn("doctor", field="doctor__user__full_name", title="Doctor"),
        DataTableColumn("branch", field="branch__name", title="Branch"),
        DataTableColumn("visit_kind", title="Kind", render=lambda o, v: o.get_visit_kind_display()),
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
            render=lambda o, v: reverse("appointments:detail", kwargs={"pk": o.pk}),
        ),
    ]

    def get_base_queryset(self):
        queryset = Appointment.objects.select_related("patient", "doctor__user", "branch")
        params = self.request.GET
        if params.get("doctor"):
            queryset = queryset.filter(doctor_id=params["doctor"])
        if params.get("branch"):
            queryset = queryset.filter(branch_id=params["branch"])
        if params.get("status"):
            queryset = queryset.filter(status=params["status"])
        if params.get("day"):
            day = parse_day(params["day"] + "T00:00:00")
            if day:
                queryset = queryset.filter(start_at__date=day)
        return queryset


class AppointmentListView(DashboardPermissionMixin, TemplateView):
    template_name = "appointments/list.html"
    permission_required = "appointments.view_appointment"
    page_title = _("Appointments")
    active_menu = "appointments"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        today = timezone.localdate()
        context.update(
            {
                "doctors": list(Doctor.objects.bookable().select_related("user")),
                "branches": list(Branch.objects.usable()),
                "statuses": AppointmentStatus.choices,
                "today": today,
                "today_count": Appointment.objects.on(today).open().count(),
                "waiting_count": Appointment.objects.on(today).waiting().count(),
                "can_add": self.request.user.has_perm("appointments.add_appointment"),
            }
        )
        return context


class AppointmentDetailView(DashboardPermissionMixin, TemplateView):
    template_name = "appointments/detail.html"
    permission_required = "appointments.view_appointment"
    active_menu = "appointments"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        appointment = get_object_or_404(
            Appointment.objects.select_related("patient", "doctor__user", "branch", "department"),
            pk=self.kwargs["pk"],
        )
        context.update(
            {
                "appointment": appointment,
                "reminders": list(appointment.reminders.all()),
                "followups": list(appointment.followups.select_related("doctor__user")),
                "cancel_form": CancelForm(),
                "can_change": self.request.user.has_perm("appointments.change_appointment"),
                "page_title": _("Appointment"),
                "breadcrumbs": [
                    {"label": _("Appointments"), "url": reverse("appointments:list")},
                    {"label": appointment.patient.full_name},
                ],
            }
        )
        return context


# ---------------------------------------------------------------- the booking


class BookView(DashboardPermissionMixin, View):
    template_name = "appointments/book.html"
    permission_required = "appointments.add_appointment"
    active_menu = "appointment_book"

    def render_form(self, form, extra=None):
        context = {
            "form": form,
            "active_menu": self.active_menu,
            "page_title": _("Book an appointment"),
            "breadcrumbs": [
                {"label": _("Appointments"), "url": reverse("appointments:list")},
                {"label": _("Book")},
            ],
            "slots_url": reverse("appointments:slots"),
        }
        context.update(extra or {})
        return render(self.request, self.template_name, context)

    def get(self, request):
        initial = {}
        if request.GET.get("patient"):
            initial["patient"] = request.GET["patient"]
        if request.GET.get("doctor"):
            initial["doctor"] = request.GET["doctor"]
        return self.render_form(BookingForm(initial=initial, tenant=request.tenant, branch=request.branch))

    def post(self, request):
        form = BookingForm(request.POST, tenant=request.tenant, branch=request.branch)
        if not form.is_valid():
            return self.render_form(form)

        data = form.cleaned_data
        try:
            appointment = services.book(
                tenant=request.tenant,
                patient=data["patient"],
                doctor=data["doctor"],
                branch=data["branch"],
                department=data["department"],
                start_at=data["start_at"],
                actor=request.user,
                source=data["source"],
                reason=data["reason"],
            )
        except ValidationError as exc:
            # The slot engine's refusals are the useful ones: full, past, on leave.
            for message in exc.messages:
                messages.error(request, message)
            return self.render_form(form)

        messages.success(
            request,
            _("Booked: %(patient)s with %(doctor)s on %(when)s.")
            % {
                "patient": appointment.patient.full_name,
                "doctor": appointment.doctor.display_name,
                "when": timezone.localtime(appointment.start_at).strftime("%d %b, %H:%M"),
            },
        )
        return redirect("appointments:detail", pk=appointment.pk)


class SlotsView(DashboardPermissionMixin, View):
    """The open slots for one doctor on one day, as JSON for the booking screen."""

    permission_required = "appointments.view_appointment"

    def get(self, request):
        doctor = Doctor.objects.filter(pk=request.GET.get("doctor")).first()
        if doctor is None:
            return JsonResponse({"slots": [], "message": str(_("Choose a doctor first."))})

        branch = Branch.objects.filter(pk=request.GET.get("branch")).first()
        day = parse_day((request.GET.get("day") or "") + "T00:00:00") or timezone.localdate()
        slots = slots_for(doctor, day, branch, include_past=True)

        message = ""
        if not slots:
            message = (
                str(_("%(doctor)s is away that day.")) % {"doctor": doctor.display_name}
                if doctor.is_on_leave(day)
                else str(_("%(doctor)s holds no clinic on that day.")) % {"doctor": doctor.display_name}
            )
        return JsonResponse(
            {
                "day": day.isoformat(),
                "doctor": doctor.display_name,
                "slots": [s.as_dict() for s in slots],
                "message": message,
            }
        )


class NextFreeView(DashboardPermissionMixin, View):
    """ "When can you fit me in?" -- the question the front desk is actually asked."""

    permission_required = "appointments.view_appointment"

    def get(self, request):
        doctor = get_object_or_404(Doctor.objects.bookable(), pk=request.GET.get("doctor"))
        branch = Branch.objects.filter(pk=request.GET.get("branch")).first()
        slots = next_free_slots(doctor, branch, days=21, limit=8)
        return JsonResponse({"slots": [s.as_dict() for s in slots]})


class RescheduleView(DashboardPermissionMixin, View):
    """Drag-to-reschedule and the detail page's move button both land here."""

    permission_required = "appointments.change_appointment"

    def post(self, request, pk):
        appointment = get_object_or_404(Appointment.objects.all(), pk=pk)
        form = RescheduleForm(request.POST)
        if not form.is_valid():
            return self._fail(request, appointment, _("That is not a valid time."))
        try:
            services.reschedule(
                appointment,
                start_at=form.cleaned_data["start_at"],
                actor=request.user,
                reason=form.cleaned_data["reason"],
            )
        except ValidationError as exc:
            return self._fail(request, appointment, " ".join(exc.messages))

        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"ok": True, "start": appointment.start_at.isoformat()})
        messages.success(request, _("Appointment moved."))
        return redirect("appointments:detail", pk=pk)

    def _fail(self, request, appointment, message):
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"ok": False, "error": str(message)}, status=400)
        messages.error(request, message)
        return redirect("appointments:detail", pk=appointment.pk)


class CancelView(DashboardPermissionMixin, View):
    permission_required = "appointments.change_appointment"

    def post(self, request, pk):
        appointment = get_object_or_404(Appointment.objects.all(), pk=pk)
        form = CancelForm(request.POST)
        if not form.is_valid():
            messages.error(request, _("Say why it is being cancelled."))
            return redirect("appointments:detail", pk=pk)
        try:
            services.cancel(appointment, actor=request.user, reason=form.cleaned_data["reason"])
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("appointments:detail", pk=pk)
        messages.success(request, _("Appointment cancelled."))
        return redirect("appointments:detail", pk=pk)


# ----------------------------------------------------------------- the queue


class QueueActionView(DashboardPermissionMixin, View):
    """One endpoint for every step a patient takes through the OPD.

    The transitions have an order, and it is enforced in `services`, not here: the
    queue screen, the doctor's list and the board all drive the same moves, and three
    copies of the rules would be three chances to disagree.
    """

    permission_required = "appointments.change_appointment"
    ACTIONS = {
        "check-in": (services.check_in, _("Checked in.")),
        "call": (services.call, _("Called.")),
        "start": (services.start_consultation, _("Consultation started.")),
        "complete": (services.complete, _("Marked as seen.")),
        "no-show": (services.mark_no_show, _("Marked as did not attend.")),
    }

    def post(self, request, pk, action):
        appointment = get_object_or_404(Appointment.objects.all(), pk=pk)
        entry = self.ACTIONS.get(action)
        if entry is None:
            raise Http404("No such queue action.")
        handler, success = entry
        try:
            handler(appointment, actor=request.user)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            if action == "check-in":
                success = _("Checked in. Token %(token)s.") % {"token": appointment.token_no}
            messages.success(request, success)
        return redirect(request.POST.get("next") or reverse("appointments:queue"))


class CallNextView(DashboardPermissionMixin, View):
    permission_required = "appointments.change_appointment"

    def post(self, request):
        doctor = get_object_or_404(Doctor.objects.alive(), pk=request.POST.get("doctor"))
        branch = Branch.objects.filter(pk=request.POST.get("branch")).first()
        called = services.call_next(doctor, branch, actor=request.user)
        if called is None:
            messages.info(request, _("Nobody is waiting."))
        else:
            messages.success(
                request,
                _("Token %(token)s: %(patient)s.")
                % {"token": called.token_no, "patient": called.patient.full_name},
            )
        return redirect(request.POST.get("next") or reverse("appointments:queue"))


class QueueView(DashboardPermissionMixin, TemplateView):
    """The front desk's working view of today."""

    template_name = "appointments/queue.html"
    permission_required = "appointments.view_appointment"
    page_title = _("OPD queue")
    active_menu = "queue"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        day = parse_day((self.request.GET.get("day") or "") + "T00:00:00") or timezone.localdate()
        branch = self.request.branch
        doctor = Doctor.objects.filter(pk=self.request.GET.get("doctor")).first()

        rows = Appointment.objects.for_queue(doctor, branch, day)
        buckets = {key: [] for key, _label in AppointmentStatus.choices}
        for appointment in rows:
            buckets[appointment.status].append(appointment)

        context.update(
            {
                "day": day,
                "doctor": doctor,
                "doctors": list(
                    Doctor.objects.bookable()
                    .select_related("user")
                    .annotate(
                        waiting=Count(
                            "appointments",
                            filter=Q(
                                appointments__status__in=WAITING_STATUSES,
                                appointments__start_at__date=day,
                            ),
                        )
                    )
                ),
                "expected": buckets[AppointmentStatus.BOOKED] + buckets[AppointmentStatus.CONFIRMED],
                "waiting": buckets[AppointmentStatus.CHECKED_IN],
                "called": buckets[AppointmentStatus.CALLED] + buckets[AppointmentStatus.IN_CONSULTATION],
                "done": buckets[AppointmentStatus.COMPLETED],
                "missed": buckets[AppointmentStatus.NO_SHOW],
                "can_change": self.request.user.has_perm("appointments.change_appointment"),
                "board_url": reverse("appointments:board"),
            }
        )
        return context


class BoardView(DashboardPermissionMixin, TemplateView):
    """The waiting-hall display.

    Any signed-in member of staff can show it, because it runs on a screen in the
    hall that someone signs in on once a morning, not on a receptionist's own
    account. It shows tokens and first names -- enough to know you are next, not
    enough to tell the room why anyone is there.
    """

    template_name = "appointments/board.html"
    # The hall screen signs in once a morning on an account that can see the day's
    # appointments. Leaving it open to any signed-in user put an "Appointments"
    # section in the sidebar of staff who have no business with one.
    permission_required = "appointments.view_appointment"
    page_title = _("Now serving")
    active_menu = "queue"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["feed_url"] = reverse("appointments:board_feed")
        context["branch"] = self.request.branch
        context["words"] = {
            "token": _("Token"),
            "empty": _("Waiting for the first patient."),
            "nobody": _("Nobody waiting."),
            "waiting": _("%s waiting"),
            "updated": _("Updated %s"),
            "offline": _("Connection lost: showing the last update."),
            "soundOn": _("Sound on"),
            "soundOff": _("Sound off"),
        }
        return context


class BoardFeedView(DashboardPermissionMixin, View):
    """What the hall screen polls. Deliberately thin on personal detail."""

    permission_required = "appointments.view_appointment"

    def get(self, request):
        day = timezone.localdate()
        branch = request.branch
        rows = (
            Appointment.objects.for_queue(branch=branch, day=day)
            .filter(status__in=[AppointmentStatus.CALLED, AppointmentStatus.IN_CONSULTATION])
            .order_by("-called_at")[:6]
        )
        waiting = Appointment.objects.for_queue(branch=branch, day=day).waiting().order_by("token_no")

        return JsonResponse(
            {
                "now_serving": [
                    {
                        "token": a.token_no,
                        "name": first_name(a.patient),
                        "doctor": a.doctor.display_name,
                        "room": a.doctor.department.name if a.doctor.department_id else "",
                    }
                    for a in rows
                ],
                "waiting": [
                    {"token": a.token_no, "name": first_name(a.patient), "doctor": a.doctor.display_name}
                    for a in waiting[:10]
                ],
                "waiting_count": waiting.count(),
                "updated": timezone.localtime().strftime("%H:%M:%S"),
            }
        )


def first_name(patient):
    """A first name and an initial. The hall can hear the screen read out."""
    parts = (patient.full_name or "").split()
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return f"{parts[0]} {parts[-1][0]}."


# -------------------------------------------------------------- the calendar


class CalendarView(DashboardPermissionMixin, TemplateView):
    template_name = "appointments/calendar.html"
    permission_required = "appointments.view_appointment"
    page_title = _("Appointment calendar")
    active_menu = "appointment_calendar"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            {
                "doctors": list(Doctor.objects.bookable().select_related("user")),
                "branches": list(Branch.objects.usable()),
                "feed_url": reverse("appointments:calendar_feed"),
                "can_change": self.request.user.has_perm("appointments.change_appointment"),
            }
        )
        return context


class CalendarFeedView(DashboardPermissionMixin, View):
    """FullCalendar's resource-timeline feed, one resource per doctor."""

    permission_required = "appointments.view_appointment"

    def get(self, request):
        start = parse_day(request.GET.get("start")) or timezone.localdate()
        end = parse_day(request.GET.get("end")) or (start + timedelta(days=7))
        queryset = (
            Appointment.objects.filter(start_at__date__gte=start, start_at__date__lte=end)
            .exclude(status=AppointmentStatus.CANCELLED)
            .select_related("patient", "doctor__user")
        )
        if request.GET.get("doctor"):
            queryset = queryset.filter(doctor_id=request.GET["doctor"])
        if request.GET.get("branch"):
            queryset = queryset.filter(branch_id=request.GET["branch"])

        return JsonResponse(
            [
                {
                    "id": a.pk,
                    "resourceId": str(a.doctor_id),
                    "title": f"{a.patient.full_name} ({a.patient.mrn})",
                    "start": a.start_at.isoformat(),
                    "end": a.end_at.isoformat(),
                    "editable": not a.is_closed,
                    "extendedProps": {
                        "status": a.get_status_display(),
                        "statusClass": a.status_class,
                        "url": reverse("appointments:detail", kwargs={"pk": a.pk}),
                        "moveUrl": reverse("appointments:reschedule", kwargs={"pk": a.pk}),
                    },
                }
                for a in queryset
            ],
            safe=False,
        )


class CalendarResourcesView(DashboardPermissionMixin, View):
    permission_required = "appointments.view_appointment"

    def get(self, request):
        doctors = Doctor.objects.bookable().select_related("user", "department")
        if request.GET.get("department"):
            doctors = doctors.filter(department_id=request.GET["department"])
        return JsonResponse(
            [
                {
                    "id": str(d.pk),
                    "title": d.display_name,
                    "department": d.department.name if d.department_id else "",
                }
                for d in doctors
            ],
            safe=False,
        )


class DoctorDayView(DashboardPermissionMixin, TemplateView):
    """One doctor, one day: slots, who is in them, and how full it is."""

    template_name = "appointments/doctor_day.html"
    permission_required = "appointments.view_appointment"
    active_menu = "appointments"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        doctor = get_object_or_404(Doctor.objects.alive(), pk=self.kwargs["pk"])
        day = parse_day((self.request.GET.get("day") or "") + "T00:00:00") or timezone.localdate()
        branch = self.request.branch

        booked = {}
        for appointment in (
            Appointment.objects.filter(doctor=doctor, start_at__date=day)
            .select_related("patient")
            .order_by("start_at")
        ):
            booked.setdefault(appointment.start_at, []).append(appointment)

        context.update(
            {
                "doctor": doctor,
                "day": day,
                "previous_day": day - timedelta(days=1),
                "next_day": day + timedelta(days=1),
                "rows": [
                    {"slot": slot, "appointments": booked.get(slot.start, [])}
                    for slot in slots_for(doctor, day, branch, include_past=True)
                ],
                "summary": day_summary(doctor, day, branch),
                "on_leave": doctor.is_on_leave(day),
                "page_title": doctor.display_name,
                "breadcrumbs": [
                    {"label": _("Appointments"), "url": reverse("appointments:list")},
                    {"label": doctor.display_name},
                ],
            }
        )
        return context


# ------------------------------------------------------------- waiting list


class WaitingListView(DashboardPermissionMixin, TemplateView):
    template_name = "appointments/waiting_list.html"
    permission_required = "appointments.view_waitinglistentry"
    page_title = _("Waiting list")
    active_menu = "waiting_list"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        entries = WaitingListEntry.objects.filter(state=WaitingListEntry.State.WAITING).select_related(
            "patient", "doctor__user", "branch"
        )
        context.update(
            {
                "entries": [
                    {"entry": entry, "slots": next_free_slots(entry.doctor, entry.branch, limit=3)}
                    for entry in entries
                ],
                "form": WaitingListForm(tenant=self.request.tenant, branch=self.request.branch),
                "can_change": self.request.user.has_perm("appointments.add_waitinglistentry"),
            }
        )
        return context


class WaitingListAddView(DashboardPermissionMixin, View):
    permission_required = "appointments.add_waitinglistentry"

    def post(self, request):
        form = WaitingListForm(request.POST, tenant=request.tenant, branch=request.branch)
        if form.is_valid():
            entry = form.save(commit=False)
            entry.tenant = request.tenant
            entry.added_by = request.user
            entry.save()
            messages.success(request, _("Added to the waiting list."))
        else:
            for field, errors in form.errors.items():
                messages.error(request, f"{field}: {errors[0]}")
        return redirect("appointments:waiting_list")


class WaitingListBookView(DashboardPermissionMixin, View):
    permission_required = "appointments.add_appointment"

    def post(self, request, pk):
        entry = get_object_or_404(WaitingListEntry.objects.all(), pk=pk)
        form = RescheduleForm(request.POST)
        if not form.is_valid():
            messages.error(request, _("That is not a valid time."))
            return redirect("appointments:waiting_list")
        try:
            appointment = services.book_from_waiting_list(
                entry, start_at=form.cleaned_data["start_at"], actor=request.user
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("appointments:waiting_list")
        messages.success(request, _("Booked from the waiting list."))
        return redirect("appointments:detail", pk=appointment.pk)


class WaitingListCloseView(DashboardPermissionMixin, View):
    permission_required = "appointments.change_waitinglistentry"

    def post(self, request, pk):
        entry = get_object_or_404(WaitingListEntry.objects.all(), pk=pk)
        entry.state = WaitingListEntry.State.CLOSED
        entry.save(update_fields=["state", "updated_at"])
        messages.success(request, _("Taken off the waiting list."))
        return redirect("appointments:waiting_list")


class PatientAppointmentsView(DashboardPermissionMixin, View):
    """Straight from a patient record to booking them in."""

    permission_required = "appointments.add_appointment"

    def get(self, request, patient_pk):
        patient = get_object_or_404(Patient.objects.active(), pk=patient_pk)
        return redirect(f"{reverse('appointments:book')}?patient={patient.pk}")


def department_choices():
    return list(Department.objects.active())
