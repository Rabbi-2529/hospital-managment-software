"""Staff records, attendance, leave and the payroll."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal as D
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

import pytest
from openpyxl import load_workbook

from apps.core.tenancy import tenant_context
from apps.hrm import payroll, people, timekeeping
from apps.hrm.models import (
    Attendance,
    Employee,
    LeaveApplication,
    LeaveType,
    LoanRepayment,
    PayrollRun,
    Payslip,
    Punch,
    SalaryStructure,
)
from apps.masters.models import Holiday, PaymentMode, Shift
from apps.staff.models import Doctor, Leave, RosterEntry

from .test_ipd import signed_in_as  # noqa: F401

pytestmark = pytest.mark.django_db

#: A whole month that is behind us whenever this runs. Thirty days, starting on a Saturday.
MONTH = date(2025, 11, 1)


@pytest.fixture
def hr(tenant_a, branch_a, admin_a):
    with tenant_context(tenant_a):
        people.ensure_default_leave_and_pay(tenant_a)
        Shift.objects.all().delete()
        Holiday.objects.all().delete()

        class Hr:
            tenant, branch, boss = tenant_a, branch_a, admin_a
            day = Shift.objects.create(
                tenant=tenant_a,
                name="Day",
                code="DAYX",
                starts_at=time(9),
                ends_at=time(17),
                grace_minutes=10,
            )
            night = Shift.objects.create(
                tenant=tenant_a,
                name="Night",
                code="NIGHTX",
                starts_at=time(21),
                ends_at=time(7),
                grace_minutes=10,
            )
            structure = SalaryStructure.objects.get()
            cash = PaymentMode.objects.get(kind="cash")

            @staticmethod
            def user(name):
                return get_user_model().objects.create_user(
                    email=f"{name}@alpha.test",
                    password="x-pass-12345",
                    full_name=name.title(),
                    tenant=tenant_a,
                )

            @staticmethod
            def hire(name="Nasrin", basic=None, **extra):
                extra = {"gender": "female", "shift": Hr.day, "joined_on": date(2024, 1, 1), **extra}
                who = people.hire(
                    Employee(tenant=tenant_a, full_name=name, phone="017", branch=branch_a, **extra)
                )
                if basic:
                    payroll.set_salary(
                        who, structure=Hr.structure, basic=D(basic), starts_on=extra["joined_on"]
                    )
                return who

            @staticmethod
            def present(who, month=MONTH, skip=()):
                """In on every working day of the month but these."""
                start, end = people.month_bounds(month)
                sheet = timekeeping.MonthSheet([who], start, end)
                for day in sheet.days:
                    if sheet.is_working_day(who, day) and day.day not in skip:
                        Attendance.objects.create(tenant=tenant_a, employee=who, on_date=day, by_hand=True)

            @staticmethod
            def leave(code):
                return LeaveType.objects.get(code=code)

            @staticmethod
            def run(month=MONTH):
                return payroll.start_run(branch=branch_a, month=month, actor=admin_a)

        yield Hr


def at(day, hour, minute=0):
    return timezone.make_aware(datetime.combine(day, time(hour, minute)))


def slip_of(who):
    return Payslip.objects.get(employee=who)


# --------------------------------------------------------------------- employees


def test_everybody_gets_a_number_unless_they_bring_one(hr):
    first, second = hr.hire(), hr.hire("Old hand", number="OLD-7")
    assert first.number and second.number == "OLD-7"


def test_two_people_cannot_report_to_each_other(hr):
    boss = hr.hire("Boss")
    worker = hr.hire("Worker", manager=boss)
    boss.manager = worker
    with pytest.raises(ValidationError, match="reporting to each other"):
        people.change(boss)


def test_leaving_closes_the_sign_in_the_day_after(hr):
    who = hr.hire(user=hr.user("rina"))
    today = timezone.localdate()
    RosterEntry.objects.create(
        tenant=hr.tenant,
        user=who.user,
        branch=hr.branch,
        shift=hr.day,
        on_date=today + timedelta(days=3),
    )
    people.let_go(who, left_on=today, kind="resigned")
    who.user.refresh_from_db()
    assert who.user.is_active and not RosterEntry.objects.exists()
    Employee.objects.filter(pk=who.pk).update(left_on=today - timedelta(days=1))
    assert people.close_accounts(hr.tenant) == 1
    who.user.refresh_from_db()
    assert not who.user.is_active
    people.take_back(Employee.objects.get(pk=who.pk), reason="Wrong person")
    who.user.refresh_from_db()
    assert who.user.is_active


# -------------------------------------------------------------------- attendance


def test_a_clock_out_in_the_morning_finishes_the_night_before(hr):
    who = hr.hire(shift=hr.night, weekly_off=None)
    monday = date(2025, 11, 3)
    rows = [(2, who.number, "2025-11-03 20:55"), (3, who.number, "2025-11-04 07:05")]
    found = timekeeping.import_punches(hr.tenant, rows)
    assert found["added"] == 2
    row = Attendance.objects.get()
    assert (row.on_date, row.came_at, row.left_at) == (
        monday,
        at(monday, 20, 55),
        at(date(2025, 11, 4), 7, 5),
    )
    assert row.state == "present" and not row.late_minutes


def test_the_same_log_twice_changes_nothing(hr):
    who = hr.hire()
    rows = [
        (2, who.number, "03/11/2025 09:30"),
        (3, who.number, "03/11/2025 18:00"),
        (4, "999", "03/11/2025 09:00"),
    ]
    first = timekeeping.import_punches(hr.tenant, rows)
    again = timekeeping.import_punches(hr.tenant, rows)
    assert (first["added"], again["added"]) == (2, 0)
    assert first["unknown"] == [("999", 1)]
    row = Attendance.objects.get()
    assert (row.late_minutes, row.extra_minutes, row.overtime_minutes) == (30, 60, None)


def test_a_day_put_right_by_hand_is_not_written_over(hr):
    who, day = hr.hire(), date(2025, 11, 3)
    timekeeping.mark(who, day, state="present", came=time(9), left=time(17), note="Machine was down")
    timekeeping.import_punches(hr.tenant, [(2, who.number, "2025-11-03 12:00")])
    row = Attendance.objects.get()
    assert row.came_at == at(day, 9) and Punch.objects.count() == 1
    timekeeping.unmark(who, day)
    assert Attendance.objects.get().came_at == at(day, 12)


def test_one_bad_line_stops_the_whole_file(hr):
    who = hr.hire()
    with pytest.raises(ValidationError, match="Line 3"):
        timekeeping.import_punches(hr.tenant, [(2, who.number, "2025-11-03 09:00"), (3, who.number, "noon")])
    assert not Punch.objects.exists()


@pytest.mark.parametrize(
    "text",
    ["id,datetime\nE1,2025-11-03 09:00\n", "﻿User ID\tDate\tTime\nE1\t2025-11-03\t09:00\n"],
    ids=["one column", "two columns and tabs"],
)
def test_what_the_machines_export_can_be_read(text):
    rows = timekeeping.read_punches(SimpleUploadedFile("log.csv", text.encode()))
    assert rows == [(2, "E1", "2025-11-03 09:00")]


def test_working_on_a_day_off_is_all_overtime(hr):
    who, friday = hr.hire(), date(2025, 11, 7)
    row = timekeeping.mark(who, friday, state="present", came=time(10), left=time(14))
    assert row.extra_minutes == 240 and row.late_minutes == 0
    with pytest.raises(ValidationError, match="240"):
        timekeeping.settle_overtime(row, minutes=300)
    assert timekeeping.settle_overtime(row, minutes=240).overtime_minutes == 240


def test_a_day_is_absent_only_if_they_were_due(hr):
    who = hr.hire()
    Holiday.objects.create(tenant=hr.tenant, name="Founders' day", day=date(2025, 11, 4))
    sheet = timekeeping.MonthSheet([who], *people.month_bounds(MONTH))
    codes = {n: sheet.day(who, date(2025, 11, n)).code for n in (3, 4, 7)}
    assert codes == {3: "A", 4: "H", 7: "-"}


def test_somebody_on_the_roster_is_only_due_when_it_says_so(hr):
    who = hr.hire(user=hr.user("nurse1"), follows_roster=True)
    RosterEntry.objects.create(
        tenant=hr.tenant, user=who.user, branch=hr.branch, shift=hr.night, on_date=date(2025, 11, 7)
    )
    month = timekeeping.MonthSheet([who], *people.month_bounds(MONTH)).person(who)
    assert (month["absent"], month["unpaid"]) == (1, 1)


# ------------------------------------------------------------------------- leave


def next_year_monday():
    day = date(timezone.localdate().year + 1, 3, 1)
    return day + timedelta(days=(7 - day.weekday()) % 7)


def test_days_off_are_not_counted_as_leave(hr):
    who, monday = hr.hire(), next_year_monday()
    row = people.apply_for_leave(
        who, leave_type=hr.leave("CL"), from_date=monday, to_date=monday + timedelta(days=6), reason="Home"
    )
    assert row.days == 6


def test_nobody_takes_more_paid_leave_than_they_have(hr):
    who, monday = hr.hire(), next_year_monday()
    with pytest.raises(ValidationError, match="are left"):
        people.apply_for_leave(
            who,
            leave_type=hr.leave("CL"),
            from_date=monday,
            to_date=monday + timedelta(days=20),
            reason="Trip",
        )
    people.apply_for_leave(
        who, leave_type=hr.leave("LWP"), from_date=monday, to_date=monday + timedelta(days=20), reason="Trip"
    )
    with pytest.raises(ValidationError, match="already leave"):
        people.apply_for_leave(who, leave_type=hr.leave("CL"), from_date=monday, reason="Home")


def test_the_first_year_is_counted_from_the_month_they_joined(hr):
    who = hr.hire(joined_on=date(2025, 7, 10))
    assert people.entitlement(who, hr.leave("CL"), 2025) == 5
    assert people.entitlement(who, hr.leave("CL"), 2026) == 10
    man = hr.hire("Karim", gender="male")
    assert people.entitlement(man, hr.leave("ML"), 2026) == 0


def test_nobody_approves_their_own_leave_but_their_manager_can(hr):
    boss = hr.hire("Boss", user=hr.boss)
    worker = hr.hire("Worker", user=hr.user("worker"), manager=boss)
    monday = next_year_monday()
    own = people.apply_for_leave(boss, leave_type=hr.leave("CL"), from_date=monday, reason="Home")
    with pytest.raises(ValidationError, match="Somebody else"):
        people.decide_leave(own, approve=True, actor=hr.boss)
    asked = people.apply_for_leave(worker, leave_type=hr.leave("CL"), from_date=monday, reason="Home")
    with pytest.raises(ValidationError, match="Somebody else"):
        people.decide_leave(asked, approve=True, actor=worker.user)
    assert people.decide_leave(asked, approve=True, actor=boss.user).status == "approved"
    assert people.left_of(worker, hr.leave("CL"), monday.year) == 9


def test_a_doctors_leave_closes_the_clinic_and_opens_it_again(hr):
    user = hr.user("dralam")
    (
        Doctor.objects.create(tenant=hr.tenant, user=user, branch=hr.branch)
        if "branch" in {field.name for field in Doctor._meta.fields}
        else Doctor.objects.create(tenant=hr.tenant, user=user)
    )
    who, monday = hr.hire("Dr Alam", user=user), next_year_monday()
    row = people.apply_for_leave(who, leave_type=hr.leave("CL"), from_date=monday, reason="Home")
    people.decide_leave(row, approve=True, actor=hr.boss)
    assert Leave.objects.get().from_date == monday
    people.cancel_leave(row, reason="Changed plans", actor=hr.boss)
    assert not Leave.objects.exists()


def test_leftover_days_come_over_once_and_only_as_far_as_allowed(hr):
    who = hr.hire()
    year = timezone.localdate().year
    for _twice in range(2):
        people.carry_over(hr.tenant, year)
    rows = {row["type"].code: row for row in people.balances(who, year)}
    assert (rows["EL"]["moved"], rows["CL"]["moved"]) == (20, 0)


# ----------------------------------------------------------------------- payroll


def test_a_full_month_is_the_whole_salary(hr):
    who = hr.hire(basic="20000")
    hr.present(who)
    hr.run()
    # Half the basic for rent, a tenth for medicine, a twentieth for the bus.
    slip = slip_of(who)
    assert (slip.earned, slip.taken_off, slip.net) == (D("33000"), D("0"), D("33000"))


def test_days_nobody_can_account_for_come_off(hr):
    who = hr.hire(basic="20000")
    hr.present(who, skip=(3, 4))
    hr.run()
    slip = slip_of(who)
    assert slip.days_unpaid == 2 and slip.taken_off == D("2200.00")


def test_paid_leave_costs_nothing_and_unpaid_leave_does(hr):
    who = hr.hire(basic="30000")
    hr.present(who, skip=(3, 4))
    for code, day in (("CL", 3), ("LWP", 4)):
        row = people.apply_for_leave(
            who, leave_type=hr.leave(code), from_date=date(2025, 11, day), reason="Home"
        )
        people.decide_leave(row, approve=True, actor=hr.boss)
    hr.run()
    assert slip_of(who).days_unpaid == 1


def test_a_raise_in_the_middle_of_the_month_counts_from_its_day(hr):
    who = hr.hire(basic="20000")
    hr.present(who)
    payroll.set_salary(who, structure=hr.structure, percent=D("50"), starts_on=date(2025, 11, 16))
    hr.run()
    basic = slip_of(who).lines.get(label="Basic").amount
    assert basic == D("25000.00")


def test_somebody_who_joined_late_or_left_early_gets_their_days(hr):
    late = hr.hire("Late", basic="30000", joined_on=date(2025, 11, 16))
    gone = hr.hire("Gone", basic="30000")
    people.let_go(gone, left_on=date(2025, 11, 10), kind="resigned")
    hr.present(late)
    hr.present(gone)
    hr.run()
    assert slip_of(late).days_employed == 15 and slip_of(gone).days_employed == 10
    assert slip_of(late).lines.get(label="Basic").amount == D("15000.00")


def test_only_approved_overtime_is_paid_and_at_twice_the_hour(hr):
    who = hr.hire(basic="20800")
    hr.present(who)
    for friday, agreed in ((7, True), (14, False)):
        row = timekeeping.mark(who, date(2025, 11, friday), state="present", came=time(9), left=time(11))
        if agreed:
            timekeeping.settle_overtime(row, minutes=120)
    hr.run()
    assert slip_of(who).lines.get(source="overtime").amount == D("400.00")


def test_somebody_with_no_salary_is_named_and_left_out(hr):
    who = hr.hire()
    run = hr.run()
    assert payroll.without_salary(run) == [who] and not run.slips.exists()
    with pytest.raises(ValidationError, match="nobody on it"):
        payroll.approve_run(run)


def test_a_line_typed_in_stays_when_it_is_worked_out_again(hr):
    who = hr.hire(basic="20000")
    hr.present(who)
    run = hr.run()
    payroll.add_line(slip_of(who), label="Eid bonus", kind="earning", amount=D("10000"))
    Attendance.objects.filter(on_date=date(2025, 11, 3)).delete()
    payroll.work_out(run)
    slip = slip_of(who)
    assert slip.lines.filter(source="hand").count() == 1
    assert slip.net == D("33000") + D("10000") - D("1100")
    with pytest.raises(ValidationError, match="typed in"):
        payroll.drop_line(slip, slip.lines.get(label="Basic").pk)


def test_an_approved_month_is_closed_to_changes(hr):
    who = hr.hire(basic="20000")
    hr.present(who)
    run = payroll.approve_run(hr.run(), actor=hr.boss)
    assert slip_of(who).number
    for change in (
        lambda: timekeeping.mark(who, date(2025, 11, 3), state="absent"),
        lambda: payroll.work_out(run),
        lambda: payroll.add_line(slip_of(who), label="Bonus", kind="earning", amount=D("1")),
        lambda: payroll.set_salary(who, structure=hr.structure, basic=D("1000"), starts_on=date(2025, 11, 1)),
    ):
        with pytest.raises(ValidationError):
            change()
    payroll.send_back(run)
    timekeeping.mark(who, date(2025, 11, 3), state="absent")


def test_paying_in_two_goes_closes_the_run_at_the_second(hr):
    for name in ("A", "B"):
        hr.present(hr.hire(name, basic="10000"))
    run = payroll.approve_run(hr.run(), actor=hr.boss)
    first, second = run.slips.values_list("pk", flat=True)
    assert payroll.pay(run, slips=[first], mode=hr.cash)[0] == 1
    run.refresh_from_db()
    assert run.status == "approved"
    with pytest.raises(ValidationError, match="has been paid"):
        payroll.send_back(run)
    payroll.pay(run, slips=[first, second], mode=hr.cash)
    run.refresh_from_db()
    assert run.status == "paid"


def test_nobody_settles_their_own_pay(hr):
    who = hr.hire(user=hr.boss)
    row = timekeeping.mark(who, date(2025, 11, 7), state="present", came=time(9), left=time(12))
    for own in (
        lambda: payroll.set_salary(
            who, structure=hr.structure, basic=D("90000"), starts_on=MONTH, actor=hr.boss
        ),
        lambda: timekeeping.settle_overtime(row, minutes=180, actor=hr.boss),
        lambda: people.adjust(
            who, leave_type=hr.leave("CL"), year=2025, days=D("9"), reason="Why not", actor=hr.boss
        ),
    ):
        with pytest.raises(ValidationError, match="somebody else"):
            own()


# ------------------------------------------------------------------------- loans


@pytest.fixture
def lent(hr, monkeypatch):
    """5,000 out to somebody on 10,000 basic, 2,000 a month from November 2025."""

    def lend(who, amount="5000", instalment="2000"):
        loan = payroll.ask_for_loan(
            who,
            kind="loan",
            amount=D(amount),
            instalment=D(instalment),
            first_month=timezone.localdate(),
            reason="Rent",
        )
        payroll.decide_loan(loan, approve=True, actor=hr.boss)
        loan = payroll.give_loan(loan, mode=hr.cash)
        type(loan).objects.filter(pk=loan.pk).update(first_month=MONTH)
        loan.refresh_from_db()
        return loan

    return lend


def test_a_loan_comes_off_the_salary_when_the_payroll_is_approved(hr, lent):
    who = hr.hire(basic="10000")
    hr.present(who)
    loan = lent(who)
    run = hr.run()
    assert slip_of(who).lines.get(source="loan").amount == D("2000")
    assert loan.left == D("5000")
    payroll.approve_run(run)
    assert loan.left == D("3000")
    payroll.send_back(run)
    assert loan.left == D("5000") and not LoanRepayment.objects.exists()


def test_a_loan_never_takes_more_than_they_earned(hr, lent):
    who = hr.hire(basic="1000")
    hr.present(who)
    lent(who, amount="9000", instalment="9000")
    hr.run()
    slip = slip_of(who)
    assert slip.net == 0 and slip.lines.get(source="loan").amount == D("1650")


def test_the_last_salary_takes_back_all_that_it_can(hr, lent):
    who = hr.hire(basic="10000")
    hr.present(who)
    loan = lent(who)
    people.let_go(who, left_on=date(2025, 11, 30), kind="resigned")
    payroll.approve_run(hr.run())
    loan.refresh_from_db()
    assert loan.status == "settled" and loan.left == 0


def test_nobody_approves_a_loan_they_asked_for(hr):
    who = hr.hire(basic="10000")
    loan = payroll.ask_for_loan(
        who,
        kind="advance",
        amount=D("100"),
        instalment=D("100"),
        first_month=timezone.localdate(),
        reason="Bus",
        actor=hr.boss,
    )
    with pytest.raises(ValidationError, match="Somebody else"):
        payroll.decide_loan(loan, approve=True, actor=hr.boss)


# ------------------------------------------------------------------------- pages


def test_every_hr_screen_opens(hr, signed_in_as, lent):  # noqa: F811
    client = signed_in_as("HR")
    who = hr.hire(basic="10000", user=hr.user("rina"))
    hr.present(who)
    loan = lent(who)
    leave = people.apply_for_leave(
        who, leave_type=hr.leave("CL"), from_date=next_year_monday(), reason="Home"
    )
    run = hr.run()
    plain = (
        "home me employees employees_data employee_add attendance register import overtime leaves leaves_data"
    )
    plain += " leave_add balances reports structures structure_add loans loans_data loan_add runs"
    for name in plain.split():
        assert client.get(reverse(f"hrm:{name}")).status_code == 200, name
    for name, pk in (
        ("employee", who.pk),
        ("employee_edit", who.pk),
        ("leave", leave.pk),
        ("structure", hr.structure.pk),
        ("loan", loan.pk),
        ("run", run.pk),
        ("run_print", run.pk),
        ("slip", slip_of(who).pk),
        ("slip_print", slip_of(who).pk),
    ):
        assert client.get(reverse(f"hrm:{name}", args=[pk])).status_code == 200, name
    page = client.get(reverse("hrm:register"), {"month": "2025-11", "export": "csv"})
    assert "Nasrin" in page.content.decode("utf-8-sig")
    # HR makes it up and does not approve it.
    assert client.post(run.get_absolute_url(), {"action": "approve"}).status_code == 403


def test_hr_hires_marks_and_writes_down_leave(hr, signed_in_as):  # noqa: F811
    client = signed_in_as("HR")
    today = timezone.localdate()
    reply = client.post(
        reverse("hrm:employee_add"),
        {
            "full_name": "Shirin Akter",
            "gender": "female",
            "phone": "01700000000",
            "blood_group": "unknown",
            "branch": hr.branch.pk,
            "kind": "permanent",
            "joined_on": "2025-01-01",
            "shift": hr.day.pk,
            "weekly_off": "",
        },
    )
    assert reply.status_code == 302, reply.context["form"].errors
    who = Employee.objects.get()
    page = who.get_absolute_url()
    data = {
        "action": "salary",
        "salary-structure": hr.structure.pk,
        "salary-basic": "15000",
        "salary-starts_on": "2025-01-01",
        "salary-reason": "start",
    }
    if client.post(page, data).status_code != 302:
        data = {key.removeprefix("salary-"): value for key, value in data.items()}
        assert client.post(page, data).status_code == 302
    assert who.salaries.get().gross == D("24750.00")
    sheet = {
        f"state_{who.pk}": "present",
        f"came_{who.pk}": "09:30",
        f"left_{who.pk}": "",
        f"note_{who.pk}": "",
    }
    assert client.post(reverse("hrm:attendance"), sheet).status_code == 302
    row = Attendance.objects.get()
    assert row.on_date == today and row.late_minutes == 30 and row.by_hand
    # The same sheet again changes nothing, and a nonsense time is refused.
    assert client.post(reverse("hrm:attendance"), sheet).status_code == 302
    sheet[f"came_{who.pk}"] = "soon"
    assert client.post(reverse("hrm:attendance"), sheet).status_code == 400
    reply = client.post(
        reverse("hrm:leave_add"),
        {
            "employee": who.pk,
            "leave_type": hr.leave("CL").pk,
            "from_date": next_year_monday().isoformat(),
            "reason": "Home",
        },
    )
    assert reply.status_code == 302, reply.context["form"].errors
    row = LeaveApplication.objects.get()
    assert client.post(reply.url, {"action": "refuse"}).status_code == 400
    assert client.post(reply.url, {"action": "approve"}).status_code == 302
    row.refresh_from_db()
    assert row.status == "approved"


def test_people_see_their_own_payslip_and_nobody_elses(hr, client):
    mine, theirs = hr.hire("Rina", basic="10000", user=hr.user("rina")), hr.hire("Salma", basic="10000")
    for who in (mine, theirs):
        hr.present(who)
    run = hr.run()
    client.force_login(mine.user)
    own, other = (reverse("hrm:slip_print", args=[slip_of(who).pk]) for who in (mine, theirs))
    assert client.get(own).status_code == 403, "not until it is approved"
    payroll.approve_run(run)
    assert client.get(own).status_code == 200
    assert client.get(other).status_code == 403
    assert client.get(reverse("hrm:slip", args=[slip_of(mine).pk])).status_code == 403
    page = client.get(reverse("hrm:me")).content.decode()
    assert own in page and other not in page


def test_asking_for_leave_from_the_persons_own_page(hr, client):
    boss = hr.hire("Boss", user=hr.user("boss"))
    who = hr.hire("Rina", user=hr.user("rina"), manager=boss)
    stranger = hr.user("stranger")
    client.force_login(who.user)
    asked = {
        "leave_type": hr.leave("CL").pk,
        "from_date": next_year_monday().isoformat(),
        "reason": "Home",
    }
    reply = client.post(reverse("hrm:me"), asked)
    assert reply.status_code == 302, reply.context["form"].errors
    page = LeaveApplication.objects.get().get_absolute_url()
    assert client.get(page).status_code == 200
    assert client.post(page, {"action": "approve"}).status_code == 403
    client.force_login(stranger)
    assert client.get(page).status_code == 403
    assert client.get(reverse("hrm:me")).status_code == 200
    client.force_login(boss.user)
    assert page in client.get(reverse("hrm:me")).content.decode()
    assert client.post(page, {"action": "approve"}).status_code == 302


def test_the_accountant_pays_and_gets_the_file_for_the_bank(hr, signed_in_as):  # noqa: F811
    who = hr.hire(basic="10000", bank_name="City Bank", bank_account="001122334455")
    hr.present(who)
    run = hr.run()
    client = signed_in_as("Accountant")
    bank_file = reverse("hrm:bank_file", args=[run.pk])
    assert client.get(bank_file).status_code == 302
    assert client.post(run.get_absolute_url(), {"action": "again"}).status_code == 403
    payroll.approve_run(run, actor=hr.boss)
    sheet = load_workbook(BytesIO(client.get(bank_file).content)).active
    assert [cell.value for cell in sheet[2]][2:5] == ["City Bank", "001122334455", D("16500")]
    page = client.get(run.get_absolute_url())
    assert page.status_code == 200
    paid = {"action": "pay", "slip": slip_of(who).pk, "mode": hr.cash.pk, "paid_on": timezone.localdate()}
    reply = client.post(run.get_absolute_url(), paid)
    assert reply.status_code == 302
    assert PayrollRun.objects.get().status == "paid"


def test_a_contract_has_to_be_a_real_document(hr):
    who = hr.hire()
    with pytest.raises(ValidationError):
        people.add_contract(
            who,
            kind="contract",
            starts_on=date(2025, 1, 1),
            file=SimpleUploadedFile("c.pdf", b"<script>alert(1)</script>"),
        )
    made = people.add_contract(
        who,
        kind="contract",
        starts_on=date(2025, 1, 1),
        ends_on=timezone.localdate() + timedelta(days=10),
        file=SimpleUploadedFile("c.pdf", b"%PDF-1.4\n%%EOF"),
    )
    who.refresh_from_db()
    assert who.kind == "contract" and list(type(made).objects.ending()) == [made]


def test_another_hospital_sees_none_of_it(hr, client, admin_b):
    who = hr.hire(basic="10000")
    hr.present(who)
    run = hr.run()
    client.force_login(admin_b)
    for url in (who.get_absolute_url(), run.get_absolute_url(), slip_of(who).get_absolute_url()):
        assert client.get(url).status_code == 404
    assert client.get(reverse("hrm:employees_data")).json()["recordsTotal"] == 0


def test_papers_and_the_machines_log_are_uploaded_from_the_screens(hr, signed_in_as, client):  # noqa: F811
    who = hr.hire()
    signed_in_as("HR")
    page = client.get(who.get_absolute_url()).content.decode()
    assert 'enctype="multipart/form-data"' in page
    name = "document-file" if 'name="document-file"' in page else "file"
    prefix = name.removesuffix("file")
    reply = client.post(
        who.get_absolute_url(),
        {
            "action": "document",
            f"{prefix}title": "Nursing licence",
            f"{prefix}kind": "licence",
            name: SimpleUploadedFile("scan.pdf", b"%PDF-1.4\n%%EOF"),
        },
    )
    assert reply.status_code == 302
    paper = reverse("hrm:document_file", args=[who.documents.get().pk])
    assert b"".join(client.get(paper).streaming_content).startswith(b"%PDF")
    log = f"id,datetime\n{who.number},2025-11-03 08:58\n{who.number},2025-11-03 17:02\n404,2025-11-03 09:00\n"
    reply = client.post(reverse("hrm:import"), {"file": SimpleUploadedFile("log.csv", log.encode())})
    assert reply.status_code == 302 and Punch.objects.count() == 2
    bad = client.post(reverse("hrm:import"), {"file": SimpleUploadedFile("log.csv", b"name,when\n")})
    assert bad.status_code == 400
    signed_in_as("Nurse")
    assert client.get(paper).status_code == 403
