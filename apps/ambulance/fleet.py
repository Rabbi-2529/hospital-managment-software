"""Booking, sending and bringing home. The views only call this."""

from datetime import datetime, time, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.numbered import money
from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries

from .models import Ambulance, FuelFill, Trip, TripStatus, Upkeep

#: Further than this in one go is a slip of the finger on the odometer.
LONGEST_TRIP_KM = 2000


class FleetError(ValidationError):
    """A refusal the control room can act on."""


def _text(value, limit=200):
    return (value or "").strip()[:limit]


# --------------------------------------------------------------- who is free when


def why_not(ambulance, *, start, minutes, trip=None):
    """Why this vehicle cannot go then, or an empty string."""
    if not ambulance.is_active:
        return _("%(name)s is not in use.") % {"name": ambulance.name}
    garage = ambulance.upkeep.filter(
        finished_on__isnull=True, started_on__lte=timezone.localtime(start).date()
    )
    if garage.exists():
        return _("%(name)s is off the road.") % {"name": ambulance.name}
    end = start + timedelta(minutes=minutes)
    # A trip is never booked for longer than three days, so nothing older is in the way.
    others = Trip.objects.open().filter(
        ambulance=ambulance, wanted_at__lt=end, wanted_at__gt=start - timedelta(days=4)
    )
    for other in others.exclude(pk=trip.pk if trip else None):
        if other.status == TripStatus.OUT:
            # It is back when it is back, whatever time was guessed.
            until = max(other.ends_at, timezone.now() + timedelta(minutes=15))
            if until > start:
                return _("%(name)s is out on %(trip)s.") % {"name": ambulance.name, "trip": other}
        elif other.ends_at > start:
            return _("%(name)s is booked then, for %(trip)s.") % {"name": ambulance.name, "trip": other}
    return ""


def fleet_now(branch=None):
    """Every vehicle, where it is and what is next. What the control room looks at."""
    vehicles = Ambulance.objects.active().select_related("driver", "branch")
    if branch is not None:
        vehicles = vehicles.filter(branch=branch)
    trips = list(Trip.objects.open().filter(ambulance__isnull=False).order_by("wanted_at"))
    garage = {
        row.ambulance_id: row
        for row in Upkeep.objects.filter(finished_on__isnull=True, started_on__lte=timezone.localdate())
    }
    rows = []
    for vehicle in vehicles:
        own = [trip for trip in trips if trip.ambulance_id == vehicle.pk]
        out = next((trip for trip in own if trip.status == TripStatus.OUT), None)
        upkeep = garage.get(vehicle.pk)
        rows.append(
            {
                "vehicle": vehicle,
                "out": out,
                "upkeep": upkeep,
                "next": next((trip for trip in own if trip.status == TripStatus.BOOKED), None),
                "state": _("Out") if out else _("Off the road") if upkeep else _("Free"),
                "css": "badge-warning" if out else "badge-danger" if upkeep else "badge-success",
                "papers": vehicle.papers(),
                "service": service_due(vehicle),
            }
        )
    return rows


# ---------------------------------------------------------------------- trips


@transaction.atomic
def book(trip, *, actor=None):
    """Write down an unsaved trip. A vehicle can be chosen now or when it leaves."""
    with tenant_context(trip.tenant):
        _check_plan(trip)
        trip.number = DocumentSeries.take("ambulance_trip", tenant=trip.tenant, branch=trip.branch)
        trip.booked_by = actor
        trip.full_clean(exclude=["tenant"])
        trip.save()
        return trip


@transaction.atomic
def change(trip):
    """Save a booking that was edited. Once it has left, what was planned is history."""
    with tenant_context(trip.tenant):
        if _lock(trip).status != TripStatus.BOOKED:
            raise FleetError(_("That trip has already left, or was cancelled."))
        _check_plan(trip)
        trip.full_clean(exclude=["tenant"])
        trip.save()
        return trip


def _check_plan(trip):
    if trip.wanted_at < timezone.now() - timedelta(hours=1):
        raise FleetError(_("That time has passed."))
    if trip.ambulance:
        stopped = why_not(trip.ambulance, start=trip.wanted_at, minutes=trip.minutes, trip=trip)
        if stopped:
            raise FleetError(stopped)


def _lock(trip):
    return Trip.objects.select_for_update(of=("self",)).get(pk=trip.pk)


@transaction.atomic
def send(trip, *, ambulance, driver, km_out=None, attendant="", actor=None):
    with tenant_context(trip.tenant):
        trip = _lock(trip)
        if trip.status != TripStatus.BOOKED:
            raise FleetError(_("That trip has already left, or was cancelled."))
        ambulance = Ambulance.objects.select_for_update(of=("self",)).get(pk=ambulance.pk)
        now = timezone.now()
        stopped = why_not(ambulance, start=now, minutes=trip.minutes, trip=trip)
        if stopped:
            raise FleetError(stopped)
        busy = Trip.objects.filter(status=TripStatus.OUT, driver=driver).first()
        if busy:
            raise FleetError(_("%(name)s is out on %(trip)s.") % {"name": driver, "trip": busy})
        if driver.licence_until and driver.licence_until < timezone.localdate():
            raise FleetError(_("%(name)s's licence has run out.") % {"name": driver})
        km_out = ambulance.odometer if km_out is None else km_out
        if km_out < ambulance.odometer:
            raise FleetError(_("The odometer read %(km)s the last time.") % {"km": ambulance.odometer})
        trip.ambulance, trip.driver, trip.km_out = ambulance, driver, km_out
        trip.attendant = _text(attendant, 120)
        trip.status, trip.sent_at = TripStatus.OUT, now
        trip.save()
        _drive_to(ambulance, km_out)
        return trip


def _drive_to(ambulance, km):
    if km > ambulance.odometer:
        ambulance.odometer = km
        ambulance.save(update_fields=["odometer", "updated_at"])


@transaction.atomic
def reach(trip):
    with tenant_context(trip.tenant):
        trip = _lock(trip)
        if trip.status != TripStatus.OUT or trip.reached_at:
            raise FleetError(_("Only an ambulance on its way can reach somebody."))
        trip.reached_at = timezone.now()
        trip.save(update_fields=["reached_at", "updated_at"])
        return trip


def work_out(ambulance, km, waiting_minutes):
    """What a trip costs at this vehicle's rates."""
    further = max(km - ambulance.included_km, 0)
    waiting = Decimal(waiting_minutes) / 60 * ambulance.waiting_per_hour
    return money(ambulance.base_fee + further * ambulance.per_km + waiting)


@transaction.atomic
def finish(trip, *, km_in, waiting_minutes=0, charge=None, charge_note="", patient=None, actor=None):
    """Home again. A blank charge is what the vehicle's rates come to."""
    with tenant_context(trip.tenant):
        trip = _lock(trip)
        if trip.status != TripStatus.OUT:
            raise FleetError(_("That ambulance is not out."))
        if km_in < trip.km_out:
            raise FleetError(_("It left with %(km)s on the odometer.") % {"km": trip.km_out})
        km, waiting = km_in - trip.km_out, waiting_minutes or 0
        if km > LONGEST_TRIP_KM:
            raise FleetError(_("That is %(km)s km. Check the odometer.") % {"km": km})
        ambulance = Ambulance.objects.select_for_update(of=("self",)).get(pk=trip.ambulance_id)
        expected = work_out(ambulance, km, waiting)
        if charge is not None and money(charge) != expected and not _text(charge_note):
            raise FleetError(
                _("The rates come to %(amount)s. Say why it is different.") % {"amount": expected}
            )
        trip.km_in, trip.waiting_minutes = km_in, waiting
        trip.charge = expected if charge is None else money(charge)
        trip.charge_note = _text(charge_note)
        trip.patient = patient or trip.patient
        trip.status, trip.back_at, trip.closed_by = TripStatus.DONE, timezone.now(), actor
        trip.full_clean(exclude=["tenant"])
        trip.save()
        _drive_to(ambulance, km_in)
        return trip


@transaction.atomic
def name_patient(trip, *, patient):
    """Say who it was, once they have been registered. Their bill picks the charge up."""
    with tenant_context(trip.tenant):
        trip = _lock(trip)
        if trip.patient_id:
            raise FleetError(_("That trip already has its patient."))
        trip.patient = patient
        trip.save(update_fields=["patient", "updated_at"])
        return trip


@transaction.atomic
def cancel(trip, *, reason, actor=None):
    if not _text(reason):
        raise FleetError(_("Say why."))
    with tenant_context(trip.tenant):
        trip = _lock(trip)
        if trip.status != TripStatus.BOOKED:
            raise FleetError(_("Only a booking can be cancelled. One that is out has to come back."))
        trip.status, trip.cancel_reason, trip.closed_by = TripStatus.CANCELLED, _text(reason), actor
        trip.save(update_fields=["status", "cancel_reason", "closed_by", "updated_at"])
        return trip


# ------------------------------------------------------------- fuel and the garage


@transaction.atomic
def add_fuel(ambulance, *, odometer, filled_on, actor=None, **details):
    with tenant_context(ambulance.tenant):
        ambulance = Ambulance.objects.select_for_update(of=("self",)).get(pk=ambulance.pk)
        if filled_on > timezone.localdate():
            raise FleetError(_("That is in the future."))
        before = ambulance.fuel.filter(filled_on__lte=filled_on).order_by("-odometer").first()
        if before and odometer < before.odometer:
            raise FleetError(_("It read %(km)s at an earlier fill.") % {"km": before.odometer})
        fill = FuelFill(
            tenant=ambulance.tenant,
            ambulance=ambulance,
            odometer=odometer,
            filled_on=filled_on,
            added_by=actor,
            **details,
        )
        fill.full_clean(exclude=["tenant"])
        fill.save()
        _drive_to(ambulance, odometer)
        return fill


@transaction.atomic
def off_the_road(ambulance, *, actor=None, **details):
    with tenant_context(ambulance.tenant):
        if ambulance.upkeep.filter(finished_on__isnull=True).exists():
            raise FleetError(_("It is off the road already."))
        if ambulance.trips.filter(status=TripStatus.OUT).exists():
            raise FleetError(_("It is out on a trip. Bring it back first."))
        row = Upkeep(tenant=ambulance.tenant, ambulance=ambulance, added_by=actor, **details)
        row.full_clean(exclude=["tenant"])
        row.save()
        return row


@transaction.atomic
def back_on_the_road(ambulance, *, finished_on, done, cost=0, next_on=None, next_km=None):
    with tenant_context(ambulance.tenant):
        row = ambulance.upkeep.select_for_update(of=("self",)).filter(finished_on__isnull=True).first()
        if row is None:
            raise FleetError(_("It is not off the road."))
        if not row.started_on <= finished_on <= timezone.localdate():
            raise FleetError(_("That is not between the day it went in and today."))
        row.finished_on, row.done, row.cost = finished_on, _text(done, 250), money(cost)
        row.next_on, row.next_km = next_on, next_km
        row.full_clean(exclude=["tenant"])
        row.save()
        return row


def service_due(ambulance):
    """The next service, as set the last time it was in. None when nobody has set one."""
    rows = ambulance.upkeep.filter(finished_on__isnull=False)
    last = rows.exclude(next_on__isnull=True, next_km__isnull=True).order_by("-finished_on", "-pk").first()
    if last is None:
        return None
    over = bool(
        (last.next_on and last.next_on <= timezone.localdate())
        or (last.next_km and last.next_km <= ambulance.odometer)
    )
    return {"on": last.next_on, "km": last.next_km, "over": over}


# --------------------------------------------------------------------- the month


def month_report(start, end, branch=None):
    """For each vehicle: what it did, what it burned and what it brought in."""
    vehicles = Ambulance.objects.all()
    if branch is not None:
        vehicles = vehicles.filter(branch=branch)
    zone = timezone.get_current_timezone()
    first = timezone.make_aware(datetime.combine(start, time.min), zone)
    after = timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min), zone)
    trips = Trip.objects.done().filter(back_at__gte=first, back_at__lt=after, ambulance__in=vehicles)
    rows = []
    for vehicle in vehicles:
        own = [trip for trip in trips if trip.ambulance_id == vehicle.pk]
        fuel = vehicle.fuel.filter(filled_on__range=(start, end)).aggregate(
            litres=Sum("litres"), paid=Sum("amount")
        )
        upkeep = vehicle.upkeep.filter(finished_on__range=(start, end)).aggregate(paid=Sum("cost"))["paid"]
        km, litres = sum(trip.distance or 0 for trip in own), money(fuel["litres"])
        row = {
            "vehicle": vehicle,
            "trips": len(own),
            "km": km,
            "litres": litres,
            "per_litre": (Decimal(km) / litres).quantize(Decimal("0.1")) if litres and km else None,
            "fuel": money(fuel["paid"]),
            "upkeep": money(upkeep),
            "charged": money(sum(trip.charge for trip in own)),
        }
        row["left"] = row["charged"] - row["fuel"] - row["upkeep"]
        if vehicle.is_active or row["trips"] or row["fuel"] or row["upkeep"]:
            rows.append(row)
    names = ("trips", "km", "litres", "fuel", "upkeep", "charged", "left")
    labels = dict(Trip._meta.get_field("kind").choices)
    kinds = trips.order_by().values("kind").annotate(n=Count("pk")).order_by("-n")
    return {
        "rows": rows,
        "total": {name: sum(row[name] for row in rows) for name in names},
        "kinds": [(labels[row["kind"]], row["n"]) for row in kinds],
    }
