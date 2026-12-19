"""Staff check themselves in and out from the screen: a clock time like the machine's."""

from datetime import date, timedelta

from django.utils import timezone

import pytest

from apps.core.tenancy import tenant_context
from apps.hrm import timekeeping
from apps.hrm.models import Attendance, Punch

from .test_hrm import at, hr  # noqa: F401

pytestmark = pytest.mark.django_db
MONDAY = date(2025, 11, 3)


def test_in_late_and_out_makes_the_day(hr):  # noqa: F811
    who = hr.hire()
    assert timekeeping.check(who, now=at(MONDAY, 9, 25)) == "in"
    row = Attendance.objects.get(employee=who, on_date=MONDAY)
    assert row.came_at == at(MONDAY, 9, 25) and row.left_at is None and row.late_minutes > 0
    assert timekeeping.clock(who, now=at(MONDAY, 12))["is_in"]
    assert timekeeping.check(who, now=at(MONDAY, 17, 40)) == "out"
    row.refresh_from_db()
    assert row.left_at == at(MONDAY, 17, 40) and row.state == "present"
    state = timekeeping.clock(who, now=at(MONDAY, 18))
    assert not state["is_in"] and state["last"] == at(MONDAY, 17, 40)


def test_pressing_twice_is_one_press(hr):  # noqa: F811
    who = hr.hire()
    timekeeping.check(who, now=at(MONDAY, 9))
    with pytest.raises(Exception, match="a moment ago"):
        timekeeping.check(who, now=at(MONDAY, 9) + timedelta(seconds=20))
    assert Punch.objects.filter(employee=who).count() == 1


def test_a_night_shift_checks_out_the_next_morning(hr):  # noqa: F811
    who = hr.hire(name="Rafiq", shift=hr.night, weekly_off=None)
    timekeeping.check(who, now=at(MONDAY, 20, 55))
    tuesday = MONDAY + timedelta(days=1)
    assert timekeeping.clock(who, now=at(tuesday, 6))["is_in"]
    assert timekeeping.check(who, now=at(tuesday, 7, 5)) == "out"
    row = Attendance.objects.get(employee=who)
    assert (row.on_date, row.left_at) == (MONDAY, at(tuesday, 7, 5))


def test_hr_sees_who_is_in(hr):  # noqa: F811
    nasrin, karim, rina = hr.hire(), hr.hire(name="Karim"), hr.hire(name="Rina")
    timekeeping.check(nasrin, now=at(MONDAY, 8, 55))
    timekeeping.check(karim, now=at(MONDAY, 9, 5))
    timekeeping.check(karim, now=at(MONDAY, 13))
    found = timekeeping.in_now([nasrin, karim, rina], now=at(MONDAY, 14))
    assert found == [(nasrin, at(MONDAY, 8, 55))]


def test_somebody_who_has_left_cannot_check_in(hr):  # noqa: F811
    who = hr.hire(left_on=MONDAY - timedelta(days=1))
    with pytest.raises(Exception, match="does not work here"):
        timekeeping.check(who, now=at(MONDAY, 9))


def test_the_button_on_the_dashboard(client, hr):  # noqa: F811
    login = hr.user("nasrin")
    who = hr.hire(user=login, weekly_off=None)
    client.force_login(login)
    page = client.get("/dashboard/").content.decode()
    assert "You have not checked in today" in page and "/hr/me/check/" in page

    went = client.post("/hr/me/check/", {"next": "/dashboard/"})
    assert went.status_code == 302 and went["Location"] == "/dashboard/"
    assert Punch.objects.filter(employee=who).count() == 1
    page = client.get("/dashboard/").content.decode()
    assert "Checked in at" in page and "You are checked in" in page and "Check out" in page
    assert "You are checked in" in client.get("/hr/me/").content.decode()

    # Somewhere else is not where it goes back to.
    Punch.objects.filter(employee=who).update(at=timezone.now() - timedelta(minutes=5))
    away = client.post("/hr/me/check/", {"next": "https://example.com/"})
    assert away["Location"] == "/hr/me/"
    assert not timekeeping.clock(who)["is_in"]


def test_no_staff_record_no_card(client, hr):  # noqa: F811
    login = hr.user("visitor")
    client.force_login(login)
    assert "/hr/me/check/" not in client.get("/dashboard/").content.decode()
    client.post("/hr/me/check/", {"next": "/dashboard/"})
    assert not Punch.objects.exists()


def test_a_plan_without_hr_has_no_card(hr):  # noqa: F811
    from apps.subscriptions.models import Plan

    login = hr.user("shopkeeper")
    hr.hire(user=login)
    hr.tenant.plan = Plan.objects.create(name="Shop", slug="shop", modules=["pharmacy"])
    hr.tenant.save(update_fields=["plan"])
    login.refresh_from_db()
    with tenant_context(hr.tenant):
        assert timekeeping.clock_card(login) is None
