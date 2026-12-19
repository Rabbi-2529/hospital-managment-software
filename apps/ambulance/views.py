"""The control room, the calendar, the trips and the garage."""

from datetime import date, timedelta

from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardPermissionMixin
from apps.core.pages import (
    ActionsView,
    EditPage,
    FormPage,
    ListPage,
    SectionMixin,
    badge_column,
    open_column,
)
from apps.staff.views import parse_day

from . import fleet
from .forms import (
    BackForm,
    FinishForm,
    FuelForm,
    NamePatientForm,
    OffRoadForm,
    ReasonForm,
    SendForm,
    TripForm,
)
from .models import Ambulance, Driver, Trip, TripKind, TripStatus, Upkeep

VIEW = "ambulance.view_trip"


class FleetMixin(SectionMixin):
    section = (_("Ambulance"), "ambulance:home")
    section_permission = VIEW
    active_menu = "ambulance"


class HomeView(FleetMixin, View):
    permission_required = VIEW
    page_title = _("Ambulances now")

    def get(self, request):
        booked = Trip.objects.filter(status=TripStatus.BOOKED, **self.here())
        unnamed = Trip.objects.nobody_to_charge().filter(**self.here())
        return self.page(
            "ambulance/home.html",
            {
                "breadcrumbs": [],
                "fleet": fleet.fleet_now(request.branch),
                "booked": booked.select_related("ambulance", "patient").order_by("wanted_at")[:15],
                "booked_count": booked.count(),
                "late_count": booked.filter(wanted_at__lt=timezone.now()).count(),
                "unnamed_count": unnamed.count(),
                "licences": [
                    (driver, *paper) for driver in Driver.objects.active() for paper in driver.papers()
                ],
            },
        )


# -------------------------------------------------------------------- calendar


class CalendarView(FleetMixin, View):
    permission_required = VIEW
    page_title = _("Ambulance calendar")
    active_menu = "ambulance_calendar"

    def get(self, request):
        vehicles = Ambulance.objects.active().filter(**self.here())
        return self.page("ambulance/calendar.html", {"vehicles": vehicles})


class CalendarFeedView(DashboardPermissionMixin, View):
    """FullCalendar's events: trips as blocks, days in the garage as bars along the top."""

    permission_required = VIEW

    def get(self, request):
        start = parse_day(request.GET.get("start")) or timezone.localdate()
        end = parse_day(request.GET.get("end")) or start + timedelta(days=7)
        trips = Trip.objects.exclude(status=TripStatus.CANCELLED).filter(
            wanted_at__date__gte=start, wanted_at__date__lte=end
        )
        garage = Upkeep.objects.filter(started_on__lte=end).exclude(finished_on__lt=start)
        vehicle = request.GET.get("vehicle", "")
        if vehicle.isdigit():
            trips, garage = trips.filter(ambulance_id=vehicle), garage.filter(ambulance_id=vehicle)
        if request.branch:
            trips = trips.filter(branch=request.branch)
            garage = garage.filter(ambulance__branch=request.branch)
        events = [
            {
                "title": f"{trip.ambulance.name if trip.ambulance else _('No vehicle yet')}: {trip.to_place}",
                "start": timezone.localtime(trip.sent_at or trip.wanted_at).isoformat(),
                "end": timezone.localtime(trip.back_at or trip.ends_at).isoformat(),
                "url": trip.get_absolute_url(),
            }
            for trip in trips.select_related("ambulance")
        ] + [
            {
                "title": f"{row.ambulance.name}: {row.what}",
                "start": row.started_on.isoformat(),
                "end": ((row.finished_on or max(end, timezone.localdate())) + timedelta(days=1)).isoformat(),
                "allDay": True,
                "url": row.ambulance.get_absolute_url(),
            }
            for row in garage.select_related("ambulance")
        ]
        return JsonResponse(events, safe=False)


# ----------------------------------------------------------------------- trips


class TripTable(ServerSideDataTableView):
    model = Trip
    permission_required = VIEW
    export_filename = "ambulance-trips"
    default_order = ("-wanted_at", "-pk")
    columns = [
        DataTableColumn("number", title=_("No.")),
        DataTableColumn("wanted_at", title=_("When"), searchable=False),
        DataTableColumn("patient", field="patient__full_name", title=_("Patient")),
        DataTableColumn("caller", title=_("Who called")),
        DataTableColumn("from_place", title=_("From")),
        DataTableColumn("to_place", title=_("To")),
        DataTableColumn("ambulance", field="ambulance__name", title=_("Ambulance")),
        DataTableColumn(
            "km", title=_("km"), orderable=False, searchable=False, render=lambda t, _v: t.distance
        ),
        DataTableColumn("charge", title=_("Charge"), searchable=False, css_class="text-end"),
        badge_column(),
        open_column("ambulance:trip"),
    ]

    def get_base_queryset(self):
        rows = Trip.objects.select_related("patient", "ambulance")
        return rows.filter(branch=self.request.branch) if self.request.branch else rows

    def filter_queryset(self, queryset):
        show = self.request.GET.get("show")
        if show == "unnamed":
            return queryset.nobody_to_charge()
        return queryset.filter(status=show) if show in TripStatus.values else queryset


class TripListView(FleetMixin, ListPage):
    permission_required = VIEW
    page_title = _("Ambulance trips")
    active_menu = "ambulance_trips"
    table, data_url = TripTable, "ambulance:trips_data"
    filters = [
        ("", _("All")),
        ("booked", _("Booked")),
        ("out", _("Out")),
        ("done", _("Back")),
        ("unnamed", _("Nobody to charge")),
    ]
    add = (_("Book an ambulance"), "ambulance:trip_add", "ambulance.add_trip")


class TripAddView(FleetMixin, FormPage):
    permission_required = "ambulance.add_trip"
    page_title = _("Book an ambulance")
    active_menu, crumb = "ambulance_trips", (_("Trips"), "ambulance:trips")
    form_class, save_label, done = TripForm, _("Book it"), _("Booked.")

    def initial(self):
        branch = self.branch()
        kind = self.request.GET.get("kind")
        start = {"wanted_at": timezone.localtime().replace(second=0, microsecond=0)}
        if self.request.GET.get("patient", "").isdigit():
            start["patient"] = self.request.GET["patient"]
        # Most trips end here, or start here.
        if kind == TripKind.HOME:
            return {**start, "kind": kind, "from_place": branch.name}
        return {**start, "to_place": branch.name}

    def save(self, form):
        trip = form.save(commit=False)
        trip.branch = trip.ambulance.branch if trip.ambulance else self.branch()
        return fleet.book(trip, actor=self.request.user)


class TripEditView(FleetMixin, EditPage):
    permission_required = "ambulance.change_trip"
    page_title = _("Change a booking")
    active_menu, crumb = "ambulance_trips", (_("Trips"), "ambulance:trips")
    form_class = TripForm

    def row(self):
        return get_object_or_404(Trip.objects.all(), pk=self.kwargs["pk"])

    def save(self, form):
        return fleet.change(form.save(commit=False))


def _trip(pk):
    rows = Trip.objects.select_related("patient", "ambulance", "driver", "branch", "booked_by", "closed_by")
    return get_object_or_404(rows, pk=pk)


class TripView(FleetMixin, ActionsView):
    permission_required = VIEW
    active_menu, crumb = "ambulance_trips", (_("Trips"), "ambulance:trips")
    template = "ambulance/trip.html"
    ACTIONS = {
        "send": ("ambulance.dispatch_trip", SendForm, _("On its way.")),
        "reach": ("ambulance.dispatch_trip", None, _("Noted.")),
        "finish": ("ambulance.dispatch_trip", FinishForm, _("Back.")),
        "name": ("ambulance.change_trip", NamePatientForm, _("Saved. The charge is on their account.")),
        "cancel": ("ambulance.change_trip", ReasonForm, _("Cancelled.")),
    }

    def find(self, pk):
        return _trip(pk)

    def form(self, name, trip, data=None):
        args = self.form_args()
        if name == "finish":
            args["has_patient"] = trip.patient_id is not None
        return self.ACTIONS[name][1](data, **args)

    def context(self, trip):
        args = self.form_args()
        context = {
            "trip": trip,
            "page_title": trip.number,
            "can_edit": trip.status == TripStatus.BOOKED
            and self.request.user.has_perm("ambulance.change_trip"),
            "name_form": NamePatientForm(**args),
            "cancel_form": ReasonForm(**args),
            "finish_form": self.form("finish", trip),
        }
        if trip.status == TripStatus.BOOKED:
            vehicle = trip.ambulance or next(
                (row["vehicle"] for row in fleet.fleet_now(self.request.branch) if row["state"] == _("Free")),
                None,
            )
            start = {"ambulance": vehicle, "driver": vehicle.driver if vehicle else None}
            context["send_form"] = SendForm(initial=start, **args)
        if trip.status == TripStatus.DONE and trip.kind == TripKind.PICKUP and trip.patient_id:
            context["arrive_url"] = f"{reverse('emergency:add')}?patient={trip.patient_id}&trip={trip.pk}"
        return context

    def do_send(self, trip, data):
        fleet.send(trip, actor=self.request.user, **data)

    def do_reach(self, trip, _post):
        fleet.reach(trip)

    def do_finish(self, trip, data):
        fleet.finish(trip, actor=self.request.user, **data)

    def do_name(self, trip, data):
        fleet.name_patient(trip, **data)

    def do_cancel(self, trip, data):
        fleet.cancel(trip, actor=self.request.user, **data)


class TripPrintView(FleetMixin, View):
    """The sheet that rides with them, with room to write on."""

    permission_required = VIEW

    def get(self, request, pk):
        trip = _trip(pk)
        return self.page("ambulance/print/trip.html", {"trip": trip, "page_title": trip.number})


# ------------------------------------------------------------------ the garage


class VehicleListView(FleetMixin, View):
    permission_required = "ambulance.view_ambulance"
    page_title = _("Vehicles")
    active_menu = "ambulance_vehicles"

    def get(self, request):
        idle = Ambulance.objects.filter(is_active=False, **self.here())
        return self.page("ambulance/vehicles.html", {"fleet": fleet.fleet_now(request.branch), "idle": idle})


class VehicleView(FleetMixin, ActionsView):
    permission_required = "ambulance.view_ambulance"
    active_menu, crumb = "ambulance_vehicles", (_("Vehicles"), "ambulance:vehicles")
    template = "ambulance/vehicle.html"
    ACTIONS = {
        "fuel": ("ambulance.add_fuelfill", FuelForm, _("Fuel saved.")),
        "off": ("ambulance.add_upkeep", OffRoadForm, _("Taken off the road.")),
        "back": ("ambulance.change_upkeep", BackForm, _("Back on the road.")),
    }

    def find(self, pk):
        return get_object_or_404(Ambulance.objects.select_related("driver", "branch"), pk=pk)

    def context(self, vehicle):
        args = self.form_args()
        return {
            "vehicle": vehicle,
            "page_title": vehicle.name,
            "papers": vehicle.papers(),
            "service": fleet.service_due(vehicle),
            "open_upkeep": vehicle.upkeep.filter(finished_on__isnull=True).first(),
            "trips": vehicle.trips.select_related("patient")[:10],
            "fills": vehicle.fuel.select_related("driver")[:10],
            "upkeep": vehicle.upkeep.filter(finished_on__isnull=False)[:10],
            "fuel_form": FuelForm(initial={"driver": vehicle.driver, "odometer": vehicle.odometer}, **args),
            "off_form": OffRoadForm(**args),
            "back_form": BackForm(**args),
        }

    def do_fuel(self, vehicle, data):
        fleet.add_fuel(vehicle, actor=self.request.user, **data)

    def do_off(self, vehicle, data):
        fleet.off_the_road(vehicle, actor=self.request.user, **data)

    def do_back(self, vehicle, data):
        fleet.back_on_the_road(vehicle, **data)


class ReportView(FleetMixin, View):
    permission_required = "ambulance.report_trip"
    page_title = _("What the ambulances cost")
    active_menu = "ambulance_report"

    def get(self, request):
        today = timezone.localdate()
        start = parse_day(request.GET.get("from")) or date(today.year, today.month, 1)
        end = parse_day(request.GET.get("to")) or today
        if end < start:
            start, end = end, start
        return self.page(
            "ambulance/report.html",
            {"start": start, "end": end, **fleet.month_report(start, end, request.branch)},
        )
