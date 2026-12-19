"""The report centre, the dashboards, and reports that go out by themselves."""

import io
from datetime import date, datetime, timedelta
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

import pytest
from openpyxl import load_workbook

from apps.billing import cash, reports
from apps.core.tenancy import tenant_context
from apps.ipd.models import Admission, BedStay
from apps.masters.models import Department
from apps.notifications.channels import SendError
from apps.reports import export, kit, library, panels, sending
from apps.reports.models import Often, ReportDelivery, ReportSchedule
from apps.reports.periods import LONGEST_DAYS, Period, resolve

from .test_billing import cover, desk  # noqa: F401
from .test_ipd import (  # noqa: F401
    admit,
    doctor,
    make_patient,
    patient,
    sign,
    signed_in_as,
    stay,
    wards,
)
from .test_pharmacy import shop  # noqa: F401

pytestmark = pytest.mark.django_db

TODAY = date(2026, 3, 15)  # a Sunday


def now_in(days=0):
    return resolve("custom", timezone.localdate() - timedelta(days=days), timezone.localdate())


def run(key, period=None, **narrowed):
    return kit.REPORTS[key].run(kit.Filters(period or now_in(), **narrowed))


# ----------------------------------------------------------------------- the dates


@pytest.mark.parametrize(
    ("preset", "start", "end"),
    [
        ("today", TODAY, TODAY),
        ("yesterday", date(2026, 3, 14), date(2026, 3, 14)),
        ("week", date(2026, 3, 9), TODAY),
        ("month", date(2026, 3, 1), TODAY),
        ("last_month", date(2026, 2, 1), date(2026, 2, 28)),
        ("year", date(2026, 1, 1), TODAY),
        ("rubbish", date(2026, 3, 1), TODAY),
        ("custom", date(2026, 3, 1), TODAY),
    ],
)
def test_the_presets(preset, start, end):
    found = resolve(preset, today=TODAY)
    assert (found.start, found.end) == (start, end)


def test_dates_the_wrong_way_round_or_too_far_apart_are_put_right():
    assert resolve("custom", "2026-03-10", "2026-03-01").start == date(2026, 3, 1)
    assert resolve("custom", "2026-02-31", "2026-03-01").days == [date(2026, 3, 1)]
    assert len(resolve("custom", "1990-01-01", "2026-03-01").days) == LONGEST_DAYS


# --------------------------------------------------------------------- the figures


def test_what_was_collected_is_the_same_here_as_in_billing(desk, shop, patient):  # noqa: F811
    bill = desk.bill("1000", "500")
    from apps.billing import ledger

    ledger.issue(bill, actor=desk.cashier)
    desk.pay(bill, "900")
    cash.take_deposit(
        patient,
        [{"mode": desk.modes["card"], "amount": D("300"), "reference": "X"}],
        actor=desk.cashier,
        branch=desk.branch,
    )
    today = timezone.localdate()
    sheet = run("revenue", now_in(3))
    assert sheet.total["taken"] == reports.collections(today, today)["total"]["net"] == D("1200")
    assert sheet.total["billed"] == D("1500")
    assert len(sheet.rows) == 4 and sheet.rows[0]["taken"] == 0
    assert run("charges").total["amount"] == D("1500")
    assert run("dues").total["due"] == D("600")


def test_income_goes_to_the_department_of_the_service(desk):  # noqa: F811
    from apps.billing import ledger

    surgery = Department.objects.create(tenant=desk.tenant, branch=desk.branch, name="Surgery X", code="SUX")
    bill = ledger.open_bill(desk.who, branch=desk.branch, actor=desk.cashier)
    ledger.add_service(bill, service=desk.service(price="700", department=surgery))
    ledger.add_service(bill, service=desk.service(price="300"))
    ledger.issue(desk.again(bill), actor=desk.cashier)
    rows = {row["name"]: row for row in run("departments").rows}
    assert rows["Surgery X"]["amount"] == D("700") and rows["Surgery X"]["share"] == D("70.0")
    assert sum(row["amount"] for row in rows.values()) == D("1000")


def test_a_bed_is_full_for_the_nights_somebody_was_in_it(tenant_a, stay):  # noqa: F811
    """Came three days ago and is still there: in at the end of each of those days."""
    with tenant_context(tenant_a):
        came = timezone.make_aware(
            datetime.combine(timezone.localdate() - timedelta(days=3), datetime.min.time())
        ) + timedelta(hours=10)
        Admission.objects.filter(pk=stay.pk).update(admitted_at=came)
        BedStay.objects.filter(admission=stay).update(started_at=came)
        sheet = run("census", now_in(4))
        assert [row["inside"] for row in sheet.rows] == [0, 1, 1, 1, 1]
        assert [row["came"] for row in sheet.rows] == [0, 1, 0, 0, 0]
        beds = library.beds_here().count()
        assert sheet.total["full"] == kit.percent(4, 5 * beds)
        later = resolve("custom", timezone.localdate(), timezone.localdate() + timedelta(days=1))
        assert run("census", later).rows[1]["inside"] is None


def test_the_length_of_a_stay_is_counted_in_nights(tenant_a, stay):  # noqa: F811
    with tenant_context(tenant_a):
        now = timezone.now()
        Admission.objects.filter(pk=stay.pk).update(
            status="discharged", admitted_at=now - timedelta(days=4), discharged_at=now, outcome="recovered"
        )
        sheet = run("stays")
        assert sheet.total["left"] == 1 and sheet.total["average"] == 4


def test_every_report_runs_with_nothing_in_it_and_makes_both_files(tenant_a, branch_a):
    with tenant_context(tenant_a):
        for report in kit.REPORTS.values():
            sheet = report.run(kit.Filters(now_in(2), branch=branch_a))
            for kind in export.TYPES:
                assert export.make(kind, sheet, report.title, ["A", "B"])


def test_a_report_shows_one_hospital_only(desk, tenant_b, branch_b):  # noqa: F811
    from apps.billing import ledger

    ledger.issue(desk.bill("1000"), actor=desk.cashier)
    with tenant_context(tenant_b):
        assert run("revenue").total["billed"] == 0
        assert run("dues").rows == []


# ----------------------------------------------------------------------- the files


def test_a_name_cannot_become_a_sum_in_a_spreadsheet():
    sheet = kit.Sheet(
        [kit.Column("name", "Name"), kit.Column("n", "Amount", kit.MONEY)],
        [{"name": '=HYPERLINK("http://x")', "n": D("-5.50")}],
        {"n": D("-5.50")},
    )
    text = export.as_csv(sheet).decode("utf-8-sig")
    assert "'=HYPERLINK" in text and "-5.50" in text and "'-5.50" not in text
    page = load_workbook(io.BytesIO(export.as_xlsx(sheet, "T", ["Hospital"]))).active
    cells = {cell.value: cell.data_type for row in page for cell in row if cell.value is not None}
    assert cells['=HYPERLINK("http://x")'] == "s"
    assert page.cell(row=page.max_row, column=1).value == "Total"
    assert page.cell(row=page.max_row, column=2).value == -5.5


# ------------------------------------------------------------------------ the pages


def test_every_report_opens_prints_and_downloads(client, admin_a, branch_a):
    client.force_login(admin_a)
    home = client.get(reverse("reports:home")).content.decode()
    for key in kit.REPORTS:
        url = reverse("reports:report", args=[key])
        assert url in home
        assert client.get(url).status_code == 200
        assert client.get(url, {"as": "print", "preset": "week"}).status_code == 200
        answer = client.get(url, {"as": "xlsx", "branch": branch_a.pk})
        assert answer["Content-Disposition"].startswith("attachment")
        assert client.get(url, {"as": "csv"}).status_code == 200
    assert client.get("/reports/nothing/").status_code == 404


def test_nonsense_in_the_address_is_left_out(client, admin_a, branch_b):
    client.force_login(admin_a)
    url = reverse("reports:report", args=["revenue"])
    answer = client.get(url, {"branch": branch_b.pk, "start": "2026-99-99", "preset": "custom"})
    assert answer.status_code == 200 and answer.context["filters"].branch is None


@pytest.mark.parametrize(
    ("role", "allowed", "barred"),
    [
        ("Accountant", "revenue", "attendance"),
        ("HR", "attendance", "revenue"),
        ("Pharmacy Manager", "stock_value", "revenue"),
        ("Pathologist", "lab_times", "diagnoses"),
    ],
)
def test_people_see_the_reports_of_their_own_work(signed_in_as, role, allowed, barred):  # noqa: F811
    client = signed_in_as(role)
    home = client.get(reverse("reports:home")).content.decode()
    assert reverse("reports:report", args=[allowed]) in home
    assert reverse("reports:report", args=[barred]) not in home
    assert client.get(reverse("reports:report", args=[allowed])).status_code == 200
    for how in ({}, {"as": "csv"}):
        assert client.get(reverse("reports:report", args=[barred]), how).status_code == 403


def test_somebody_with_no_reports_has_no_report_centre(signed_in_as):  # noqa: F811
    client = signed_in_as("Nurse")
    assert client.get(reverse("reports:home")).status_code == 403
    assert reverse("reports:home") not in client.get(reverse("core:dashboard")).content.decode()


# ------------------------------------------------------------------- the dashboards


def test_the_dashboard_shows_each_role_its_own_figures(signed_in_as, desk):  # noqa: F811
    client = signed_in_as("Cashier")
    assert "Collected today" not in client.get(reverse("core:dashboard")).content.decode()
    client = signed_in_as("Accountant")
    page = client.get(reverse("core:dashboard")).content.decode()
    assert "Collected today" in page and "Staff in today" not in page


def test_the_dashboard_does_not_ask_more_as_it_fills_up(
    client, desk, django_assert_max_num_queries  # noqa: F811
):
    for _n in range(5):
        desk.visit()
    with tenant_context(desk.tenant), django_assert_max_num_queries(45):
        assert panels.tiles(desk.boss)
        panels.charts(desk.boss)


# --------------------------------------------------------------------- by themselves


@pytest.fixture
def schedule(tenant_a, branch_a, admin_a):
    with tenant_context(tenant_a):
        row = ReportSchedule.objects.create(tenant=tenant_a, report="revenue", added_by=admin_a)
        row.people.add(admin_a)
        ReportSchedule.objects.filter(pk=row.pk).update(created_at=timezone.now() - timedelta(days=90))
        yield ReportSchedule.objects.get(pk=row.pk)


@pytest.mark.parametrize(
    ("often", "day", "covers"),
    [
        (Often.DAILY, TODAY, Period(date(2026, 3, 14), date(2026, 3, 14))),
        (Often.WEEKLY, TODAY, Period(date(2026, 3, 8), date(2026, 3, 14))),
        (Often.MONTHLY, date(2026, 3, 1), Period(date(2026, 2, 1), date(2026, 2, 28))),
    ],
)
def test_a_scheduled_report_covers_whole_days(schedule, often, day, covers):
    schedule.often = often
    assert schedule.due_day(TODAY) == day
    found = schedule.period_for(day)
    assert (found.start, found.end) == (covers.start, covers.end)


def test_it_goes_once_however_often_the_job_runs(schedule, admin_a, mailoutbox, capsys):
    call_command("send_reports")
    call_command("send_reports")
    assert len(mailoutbox) == 1 and mailoutbox[0].to == [admin_a.email]
    name, data, kind = mailoutbox[0].attachments[0]
    assert name.endswith(".xlsx") and load_workbook(io.BytesIO(data))
    assert ReportDelivery.objects.get().sent_to == admin_a.full_name


def test_a_job_that_did_not_run_on_the_day_still_sends_the_week(schedule, tenant_a, mailoutbox):
    ReportSchedule.objects.filter(pk=schedule.pk).update(often="weekly", weekday=6)
    tuesday = timezone.localdate()
    while tuesday.weekday() != 1:
        tuesday += timedelta(days=1)
    assert sending.send_due(tenant_a, tuesday) == (1, 0)
    assert sending.send_due(tenant_a, tuesday + timedelta(days=1)) == (0, 0)


def test_somebody_who_may_no_longer_see_it_stops_getting_it(schedule, tenant_a, admin_a, mailoutbox):
    admin_a.roles.clear()
    sending.send_due(tenant_a)
    assert mailoutbox == []
    sent = ReportDelivery.objects.get()
    assert sent.left_out == admin_a.full_name and "Nobody" in sent.error


def test_a_mail_server_that_is_down_is_tried_again(schedule, tenant_a, monkeypatch, mailoutbox):
    def broken(*_args, **_kwargs):
        raise SendError("down", again=True)

    with monkeypatch.context() as patch:
        patch.setattr(sending, "send_email", broken)
        assert sending.send_due(tenant_a) == (0, 1)
    assert sending.send_due(tenant_a) == (1, 0)
    assert len(mailoutbox) == 1


def test_a_schedule_only_takes_people_who_may_see_the_report(client, tenant_a, admin_a, branch_a):
    client.force_login(admin_a)
    nurse = get_user_model().objects.create_user(
        email="n@alpha.test", password="x-pass-12345", full_name="Nurse N", tenant=tenant_a
    )
    data = {"report": "revenue", "often": "daily", "weekday": 6, "file_kind": "csv", "is_active": "on"}
    url = reverse("reports:schedule_add")
    answer = client.post(url, {**data, "people": [nurse.pk]})
    assert "They may not see this report: Nurse N" in answer.content.decode()
    assert client.post(url, {**data, "people": [admin_a.pk]}).status_code == 302
    with tenant_context(tenant_a):
        row = ReportSchedule.objects.get()
    page = reverse("reports:schedule", args=[row.pk])
    assert client.get(page).status_code == 200
    client.post(page, {"action": "send"})
    client.post(page, {"action": "delete"})
    with tenant_context(tenant_a):
        assert not ReportSchedule.objects.exists()


def test_hr_cannot_open_a_schedule_for_the_takings(signed_in_as, schedule):  # noqa: F811
    client = signed_in_as("HR")
    page = reverse("reports:schedule", args=[schedule.pk])
    assert client.get(page).status_code == 403
    assert client.post(page, {"action": "send"}).status_code == 403
    assert page not in client.get(reverse("reports:home")).content.decode()
