"""Booking, sending and bringing home the ambulances, and what they cost."""

from datetime import timedelta
from decimal import Decimal as D

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

import pytest

from apps.ambulance import fleet
from apps.ambulance.models import Ambulance, Driver, Trip, TripStatus
from apps.billing import charges
from apps.core.tenancy import tenant_context
from apps.ipd.billing import post_charges

from .test_ipd import admit, doctor, patient, signed_in_as, stay, wards  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def garage(tenant_a, branch_a, admin_a, patient):  # noqa: F811
    with tenant_context(tenant_a):

        class Garage:
            tenant, branch, boss, who = tenant_a, branch_a, admin_a, patient
            driver = Driver.objects.create(tenant=tenant_a, name="Jamal", phone="0171", licence_no="L1")
            other = Driver.objects.create(tenant=tenant_a, name="Rafiq", phone="0172", licence_no="L2")
            van = Ambulance.objects.create(
                tenant=tenant_a,
                branch=branch_a,
                name="Amb 1",
                plate="DHA-11-1111",
                driver=driver,
                odometer=1000,
                base_fee=D("800"),
                included_km=10,
                per_km=D("40"),
                waiting_per_hour=D("200"),
            )

            @staticmethod
            def book(hours=0, **extra):
                extra = {"caller": "Salma", "caller_phone": "0180", "minutes": 60, **extra}
                return fleet.book(
                    Trip(
                        tenant=tenant_a,
                        branch=branch_a,
                        from_place="Mirpur",
                        to_place="Here",
                        wanted_at=timezone.now() + timedelta(hours=hours),
                        **extra,
                    ),
                    actor=admin_a,
                )

            @staticmethod
            def out(**extra):
                return fleet.send(Garage.book(**extra), ambulance=Garage.van, driver=Garage.driver)

        yield Garage


def test_one_vehicle_is_not_in_two_places(garage):
    garage.book(hours=2, ambulance=garage.van)
    with pytest.raises(ValidationError):
        garage.book(hours=2.5, ambulance=garage.van)
    garage.book(hours=4, ambulance=garage.van)
    assert Trip.objects.count() == 2


def test_a_driver_who_is_out_or_has_no_licence_is_not_sent(garage):
    second = Ambulance.objects.create(tenant=garage.tenant, branch=garage.branch, name="Amb 2", plate="DHA-2")
    garage.out()
    with pytest.raises(ValidationError, match="is out on"):
        fleet.send(garage.book(), ambulance=second, driver=garage.driver)
    Driver.objects.filter(pk=garage.other.pk).update(licence_until=timezone.localdate() - timedelta(days=1))
    garage.other.refresh_from_db()
    with pytest.raises(ValidationError, match="run out"):
        fleet.send(garage.book(), ambulance=second, driver=garage.other)


def test_the_charge_is_the_distance_past_what_is_included_and_the_waiting(garage):
    trip = fleet.finish(garage.out(), km_in=1025, waiting_minutes=30)
    assert trip.charge == D("800") + 15 * D("40") + D("100")
    garage.van.refresh_from_db()
    assert garage.van.odometer == 1025


def test_another_charge_needs_a_reason(garage):
    trip = garage.out()
    with pytest.raises(ValidationError):
        fleet.finish(trip, km_in=1005, charge=D("0"))
    done = fleet.finish(trip, km_in=1005, charge=D("0"), charge_note="Poor patient fund")
    assert done.charge == 0


def test_the_odometer_never_runs_backwards(garage):
    trip = garage.out()
    for km in (900, 99_000):
        with pytest.raises(ValidationError):
            fleet.finish(trip, km_in=km)
    assert Trip.objects.get().status == TripStatus.OUT


def test_a_vehicle_in_the_garage_is_not_sent(garage):
    trip = garage.book()
    fleet.off_the_road(garage.van, kind="repair", what="Brakes")
    with pytest.raises(ValidationError, match="off the road"):
        fleet.send(trip, ambulance=garage.van, driver=garage.driver)
    today = timezone.localdate()
    fleet.back_on_the_road(garage.van, finished_on=today, done="New pads", cost=D("3000"), next_km=1000)
    assert fleet.service_due(garage.van)["over"]
    assert fleet.send(trip, ambulance=garage.van, driver=garage.driver).status == TripStatus.OUT


def test_only_a_booking_can_be_cancelled(garage):
    with pytest.raises(ValidationError, match="Only a booking"):
        fleet.cancel(garage.out(), reason="Changed their mind")


def test_fuel_and_distance_make_the_month(garage):
    fleet.finish(garage.out(), km_in=1080)
    today = timezone.localdate()
    fleet.add_fuel(garage.van, odometer=1080, filled_on=today, litres=D("10"), amount=D("1100"))
    with pytest.raises(ValidationError, match="earlier fill"):
        fleet.add_fuel(garage.van, odometer=900, filled_on=today, litres=D("5"), amount=D("500"))
    report = fleet.month_report(today, today)
    row = report[0] if isinstance(report, list) else report["rows"][0]
    assert row["km"] == 80


# ----------------------------------------------------------------------- charges


def test_the_bill_waits_until_somebody_says_who_it_was(garage):
    trip = fleet.finish(garage.out(), km_in=1005)
    assert charges.unbilled_for(garage.who) == []
    fleet.name_patient(trip, patient=garage.who)
    (charge,) = charges.unbilled_for(garage.who)
    assert (charge.kind, charge.unit_price) == ("ambulance", D("800"))


def test_a_trip_during_a_stay_goes_on_the_stay(garage, stay):  # noqa: F811
    trip = fleet.finish(garage.out(patient=garage.who), km_in=1005)
    assert charges.unbilled_for(garage.who) == []
    post_charges(stay)
    assert stay.charges.filter(source_key=f"trip:{trip.pk}").count() == 1


def test_a_trip_named_after_the_stay_was_billed_is_not_lost(garage, stay):  # noqa: F811
    trip = fleet.finish(garage.out(), km_in=1005)
    type(stay).objects.filter(pk=stay.pk).update(bill_finalised_at=timezone.now())
    fleet.name_patient(trip, patient=garage.who)
    assert [charge.key for charge in charges.unbilled_for(garage.who)] == [f"trip:{trip.pk}"]


# ------------------------------------------------------------------------- pages


def test_the_coordinators_screens(garage, signed_in_as):  # noqa: F811
    client = signed_in_as("Ambulance Coordinator")
    trip = garage.out(patient=garage.who)
    for name in ("home", "calendar", "trips", "trips_data", "trip_add", "vehicles", "report"):
        assert client.get(reverse(f"ambulance:{name}")).status_code == 200, name
    feed = client.get(
        reverse("ambulance:calendar_feed"),
        {
            "start": (timezone.now() - timedelta(days=2)).isoformat(),
            "end": (timezone.now() + timedelta(days=2)).isoformat(),
        },
    )
    assert feed.status_code == 200 and len(feed.json()) >= 1
    booked = garage.book(hours=5)
    for name, pk in (
        ("trip", trip.pk),
        ("trip", booked.pk),
        ("trip_edit", booked.pk),
        ("trip_print", trip.pk),
        ("vehicle", garage.van.pk),
    ):
        assert client.get(reverse(f"ambulance:{name}", args=[pk])).status_code == 200, name


def test_the_front_desk_books_but_does_not_send(garage, signed_in_as):  # noqa: F811
    client = signed_in_as("Receptionist")
    page = reverse("ambulance:trip", args=[garage.book().pk])
    assert client.get(page).status_code == 200
    sent = {"action": "send", "send-ambulance": garage.van.pk, "send-driver": garage.driver.pk}
    assert client.post(page, sent).status_code == 403


def test_an_arrival_is_filled_in_from_the_trip(garage, signed_in_as):  # noqa: F811
    client = signed_in_as("Ambulance Coordinator")
    page = client.get(reverse("emergency:add"), {"trip": garage.out().pk})
    assert page.context["form"].initial["ambulance_no"] == "DHA-11-1111"
    assert page.context["form"].initial["brought_by"] == "Salma"


def test_another_hospital_sees_none_of_it(garage, client, admin_b):
    trip = garage.book()
    client.force_login(admin_b)
    assert client.get(reverse("ambulance:trip", args=[trip.pk])).status_code == 404
    assert client.get(reverse("ambulance:vehicle", args=[garage.van.pk])).status_code == 404


def test_somebody_collected_can_be_put_on_the_emergency_board(garage, signed_in_as):  # noqa: F811
    client = signed_in_as("Ambulance Coordinator")
    trip = fleet.finish(garage.out(patient=garage.who), km_in=1005)
    page = client.get(reverse("ambulance:trip", args=[trip.pk]))
    assert page.status_code == 200
    assert f"trip={trip.pk}" in page.context.get("arrive_url", "")
