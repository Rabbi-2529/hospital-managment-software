"""Clock times in, one state for every day out.

Absence is never written down by the machine. It is what is left over when somebody was
due in and there is no clock time, no leave and no holiday, so it has to be worked out,
and `MonthSheet` is the one place that does it. The register on the screen and the
payroll both read it, so they cannot disagree.
"""

import csv
import io
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.masters.models import Holiday
from apps.staff.models import RosterEntry

from .models import Attendance, DayState, Employee, LeaveApplication, Punch
from .people import HALF, HrError, _text, refuse_own

#: Clocking out a few minutes after the bell is not overtime.
LEAST_EXTRA_MINUTES = 30
#: Two touches this close together are one person who was not sure it had worked.
SAME_TOUCH = timedelta(minutes=2)
#: Less than this share of the shift is half a day.
HALF_SHARE = Decimal("0.6")
MAX_ROWS = 50_000
ONE, NOTHING = Decimal(1), Decimal(0)


@dataclass
class Day:
    """What one day was. `unpaid` is how much of it comes off the salary."""

    code: str
    label: object
    css: str = ""
    unpaid: Decimal = NOTHING
    worked: Decimal = NOTHING
    row: object = None


class MonthSheet:
    """Every day of some people between two dates, from one trip to each table."""

    def __init__(self, employees, start, end):
        self.employees, self.start, self.end = list(employees), start, end
        self.today = timezone.localdate()
        ids = [person.pk for person in self.employees]
        users = {person.user_id: person.pk for person in self.employees if person.user_id}
        within = {"on_date__gte": start, "on_date__lte": end}
        self.rows = {
            (row.employee_id, row.on_date): row
            for row in Attendance.objects.filter(employee__in=ids, **within).select_related("shift")
        }
        self.roster = {}
        for entry in RosterEntry.objects.filter(user__in=users, **within).select_related("shift"):
            # Somebody on a double shift is measured against the first of them.
            self.roster.setdefault((users[entry.user_id], entry.on_date), entry.shift)
        self.leave = {}
        for row in (
            LeaveApplication.objects.approved()
            .filter(employee__in=ids)
            .touching(start, end)
            .select_related("leave_type")
        ):
            self.leave.setdefault(row.employee_id, []).append(row)
        days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
        self.days = days
        self.holidays = {}
        for holiday in Holiday.objects.filter(Q(day__gte=start, day__lte=end) | Q(repeats_yearly=True)):
            for day in days:
                same = holiday.day == day or (
                    holiday.repeats_yearly and (holiday.day.month, holiday.day.day) == (day.month, day.day)
                )
                if same:
                    self.holidays.setdefault((day, holiday.branch_id), holiday)

    def holiday(self, person, day):
        return self.holidays.get((day, None)) or self.holidays.get((day, person.branch_id))

    def shift(self, person, day):
        """The shift they are due on that day, or None."""
        if person.follows_roster:
            return self.roster.get((person.pk, day))
        if day.weekday() == person.weekly_off or self.holiday(person, day):
            # On the roster all the same: somebody has to be here on Eid.
            return self.roster.get((person.pk, day))
        return self.roster.get((person.pk, day)) or person.shift

    def is_working_day(self, person, day):
        if not person.works_on(day):
            return False
        if person.follows_roster:
            return (person.pk, day) in self.roster
        return day.weekday() != person.weekly_off and not self.holiday(person, day)

    def _leave_on(self, person, day):
        return next(
            (row for row in self.leave.get(person.pk, ()) if row.from_date <= day <= row.to_date), None
        )

    def day(self, person, day):
        if not person.works_on(day):
            return Day("", "")
        row, leave = self.rows.get((person.pk, day)), self._leave_on(person, day)
        due = self.is_working_day(person, day)
        if row is not None and row.state != DayState.ABSENT:
            return self._was_here(row, leave, due)
        if leave is not None and (due or leave.leave_type.counts_days_off):
            return self._on_leave(leave, day)
        if row is not None and due:
            return Day("A", _("Absent"), "day-absent", unpaid=ONE, row=row)
        if not due:
            holiday = None if person.follows_roster else self.holiday(person, day)
            return Day("H", holiday.name, "day-off") if holiday else Day("-", _("Day off"), "day-off")
        if day >= self.today:
            return Day("", _("Not yet"))
        return Day("A", _("Absent"), "day-absent", unpaid=ONE)

    def _was_here(self, row, leave, due):
        if row.state == DayState.HALF:
            covered = leave is not None and leave.leave_type.is_paid
            unpaid = HALF if due and not covered else NOTHING
            return Day("½", _("Half day"), "day-half", unpaid=unpaid, worked=HALF, row=row)
        if row.late_minutes:
            label = _("Present, %(n)s minutes late") % {"n": row.late_minutes}
            return Day("L", label, "day-late", worked=ONE, row=row)
        return Day("P", _("Present"), "day-present", worked=ONE, row=row)

    def _on_leave(self, leave, day):
        label, unpaid = leave.leave_type.name, NOTHING if leave.leave_type.is_paid else ONE
        if leave.is_half_day:
            # The other half they were due in, and there is nothing to show they came.
            other = HALF if day < self.today else NOTHING
            unpaid = unpaid * HALF + other
        return Day(leave.leave_type.code, label, "day-leave", unpaid=unpaid)

    def person(self, person):
        """Their days, and what they add up to."""
        days = [self.day(person, day) for day in self.days]
        rows = [day.row for day in days if day.row is not None]
        return {
            "person": person,
            "days": days,
            "worked": sum((day.worked for day in days), NOTHING),
            "late": sum(1 for day in days if day.code == "L"),
            "absent": sum(1 for day in days if day.code == "A"),
            "leave": sum(1 for day in days if day.css == "day-leave"),
            "unpaid": sum((day.unpaid for day in days), NOTHING),
            "overtime": sum(row.overtime_minutes or 0 for row in rows),
        }


# ----------------------------------------------------------- from times to a day


def _bounds(shift, day):
    zone = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(day, shift.starts_at), zone)
    return start, start + shift.length


def _measure(row, shift, due):
    """Late, left early and after hours, against the shift they were due."""
    row.late_minutes = row.extra_minutes = 0
    if row.came_at is None:
        return
    stayed = (row.left_at - row.came_at) if row.left_at else None
    if shift is None or not due:
        # Not a working day, so every minute of it is extra.
        row.extra_minutes = _minutes(stayed) if stayed and not due else 0
        return
    start, end = _bounds(shift, row.on_date)
    if row.came_at > start + timedelta(minutes=shift.grace_minutes):
        row.late_minutes = _minutes(row.came_at - start)
    if row.left_at and row.left_at > end:
        extra = _minutes(row.left_at - end)
        row.extra_minutes = extra if extra >= LEAST_EXTRA_MINUTES else 0
    if stayed is not None and not row.by_hand:
        share = Decimal(stayed.total_seconds()) / Decimal(shift.length.total_seconds())
        row.state = DayState.HALF if share < HALF_SHARE else DayState.PRESENT


def _minutes(length):
    return max(0, min(int(length.total_seconds() // 60), 24 * 60))


def _refuse_closed(employee, day):
    from .payroll import closed_month

    if closed_month(employee, day):
        raise HrError(
            _("The payroll for %(month)s is approved, so its attendance is closed.")
            % {"month": f"{day:%B %Y}"}
        )


@transaction.atomic
def mark(employee, day, *, state, came=None, left=None, note="", actor=None):
    """Somebody says what the day was. `came` and `left` are times on the clock."""
    with tenant_context(employee.tenant):
        if day > timezone.localdate():
            raise HrError(_("That day has not come yet."))
        if not employee.works_on(day):
            raise HrError(_("%(name)s does not work here on that day.") % {"name": employee.full_name})
        _refuse_closed(employee, day)
        sheet = MonthSheet([employee], day, day)
        row = sheet.rows.get((employee.pk, day)) or Attendance(
            tenant=employee.tenant, employee=employee, on_date=day
        )
        zone = timezone.get_current_timezone()
        row.came_at = row.left_at = None
        if state != DayState.ABSENT:
            if left and not came:
                raise HrError(_("%(name)s: enter when they came too.") % {"name": employee.full_name})
            if came:
                row.came_at = timezone.make_aware(datetime.combine(day, came), zone)
            if left:
                # Out before in means they went home the next morning.
                out_on = day + timedelta(days=1) if left <= came else day
                row.left_at = timezone.make_aware(datetime.combine(out_on, left), zone)
        before = row.extra_minutes
        row.state, row.by_hand, row.marked_by = state, True, actor
        row.note, row.shift = _text(note), sheet.shift(employee, day)
        _measure(row, row.shift, sheet.is_working_day(employee, day))
        if row.extra_minutes != before:
            row.overtime_minutes, row.overtime_by = None, None
        row.full_clean(exclude=["tenant"])
        row.save()
        return row


@transaction.atomic
def unmark(employee, day):
    """Take back what was said by hand, and go by the clock again."""
    with tenant_context(employee.tenant):
        _refuse_closed(employee, day)
        employee.attendance.filter(on_date=day).delete()
        _rebuild(employee, {day})


def _whose_day(punch, shifts):
    """Which day a clock time belongs to: the one whose shift it is nearest.

    A nurse clocking out at seven on Tuesday morning is finishing Monday.
    """
    today = timezone.localtime(punch).date()
    best, gap = today, None
    for day in (today, today - timedelta(days=1)):
        shift = shifts(day)
        if shift is None:
            continue
        start, end = _bounds(shift, day)
        away = max(start - punch, punch - end, timedelta(0))
        if gap is None or away < gap:
            best, gap = day, away
    # Half a day from any shift they are on is nobody's shift: it is its own day.
    return best if gap is not None and gap <= timedelta(hours=8) else today


def _rebuild(employee, days):
    """Work out these days again from the clock. Rows made by hand are left alone."""
    if not days:
        return 0
    first, last = min(days) - timedelta(days=1), max(days) + timedelta(days=1)
    sheet = MonthSheet([employee], first, last)
    zone = timezone.get_current_timezone()
    punches = employee.punches.filter(
        at__gte=timezone.make_aware(datetime.combine(first, datetime.min.time()), zone),
        at__lt=timezone.make_aware(datetime.combine(last + timedelta(days=1), datetime.min.time()), zone),
    )
    by_day = {}
    for at in punches.order_by("at").values_list("at", flat=True):
        by_day.setdefault(_whose_day(at, lambda day: sheet.shift(employee, day)), []).append(at)
    count = 0
    for day in days:
        row, times = sheet.rows.get((employee.pk, day)), by_day.get(day)
        if not times or (row is not None and row.by_hand) or not employee.works_on(day):
            continue
        row = row or Attendance(tenant=employee.tenant, employee=employee, on_date=day)
        before = row.extra_minutes
        row.came_at = times[0]
        row.left_at = times[-1] if times[-1] - times[0] > SAME_TOUCH else None
        row.state, row.shift = DayState.PRESENT, sheet.shift(employee, day)
        _measure(row, row.shift, sheet.is_working_day(employee, day))
        if row.extra_minutes != before:
            row.overtime_minutes, row.overtime_by = None, None
        row.save()
        count += 1
    return count


# ------------------------------------------------------------ checking in by hand

#: A check-in and the check-out that ends it fall within this, night shifts too.
LONGEST_SHIFT = timedelta(hours=16)
#: Two presses closer than this are one press, pressed twice.
SAME_PRESS = timedelta(minutes=1)


def _recent(employee, now):
    return list(
        employee.punches.filter(at__gt=now - LONGEST_SHIFT, at__lte=now)
        .order_by("at")
        .values_list("at", flat=True)
    )


def clock(employee, now=None):
    """Where somebody stands: in (since when) or out (and when they left), from their clock."""
    now = now or timezone.now()
    times = _recent(employee, now)
    return {
        "is_in": len(times) % 2 == 1,
        "last": times[-1] if times else None,
        "first": times[0] if times else None,
    }


@transaction.atomic
def check(employee, now=None):
    """Check in, or out, from the screen: a clock time like the machine's.

    The day is then worked out again from the clock, so lateness, the hours and overtime are
    measured the same way whichever the time came from. Returns "in" or "out".
    """
    now = (now or timezone.now()).replace(microsecond=0)
    today = timezone.localtime(now).date()
    if not employee.works_on(today):
        raise HrError(_("%(name)s does not work here today.") % {"name": employee.full_name})
    if _closed(employee, today):
        raise HrError(_("This month's pay is already worked out. Ask HR to put the day right."))
    times = _recent(employee, now)
    if times and now - times[-1] < SAME_PRESS:
        raise HrError(_("That was pressed a moment ago."))
    Punch.objects.create(tenant=employee.tenant, employee=employee, at=now)
    days = {today, today - timedelta(days=1)}
    _rebuild(employee, {day for day in days if not _closed(employee, day)})
    return "out" if len(times) % 2 == 1 else "in"


def in_now(employees, now=None):
    """[(person, since)] of those checked in and not yet out, earliest first."""
    now = now or timezone.now()
    found = {}
    punches = Punch.objects.filter(employee__in=employees, at__gt=now - LONGEST_SHIFT, at__lte=now)
    for person_id, at in punches.order_by("at").values_list("employee_id", "at"):
        found.setdefault(person_id, []).append(at)
    people = {person.pk: person for person in employees}
    rows = [(people[pk], times[-1]) for pk, times in found.items() if len(times) % 2 == 1 and pk in people]
    return sorted(rows, key=lambda row: row[1])


def clock_card(user):
    """What the check-in card shows a signed-in person, or None when it is not for them."""
    tenant = getattr(user, "tenant", None)
    person = getattr(user, "employee", None) if tenant is not None else None
    if person is None or not tenant.includes("hr") or not person.works_on(timezone.localdate()):
        return None
    state = clock(person)
    today = Attendance.objects.filter(employee=person, on_date=timezone.localdate()).first()
    return {"person": person, "today": today, **state}


# --------------------------------------------------------------- from the machine

FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d-%m-%Y %H:%M:%S",
    "%d-%m-%Y %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
)
#: What the machines we have seen call their columns.
WHO = (
    "id",
    "employee id",
    "employee",
    "user id",
    "userid",
    "enroll id",
    "enrolment id",
    "ac-no.",
    "emp id",
    "no.",
)
WHEN = (
    "datetime",
    "date time",
    "date/time",
    "time stamp",
    "timestamp",
    "punch time",
    "check time",
    "checktime",
)


def _moment(text):
    text = " ".join(text.split())
    for shape in FORMATS:
        try:
            return timezone.make_aware(datetime.strptime(text, shape), timezone.get_current_timezone())
        except ValueError:
            continue
    return None


def read_punches(upload):
    """[(line, who, when)] from the file a fingerprint machine exports.

    Either one column holds the date and the time, or two do. Anything else in the file
    is ignored. Days are read day first, the way they are written here.
    """
    try:
        text = upload.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HrError(_("That is not a CSV file. Export the log as CSV and try again.")) from None
    sample = text[:2000]
    mark_ = "\t" if sample.count("\t") > sample.count(",") else ";" if ";" in sample else ","
    table = [row for row in csv.reader(io.StringIO(text), delimiter=mark_) if any(c.strip() for c in row)]
    if not table:
        raise HrError(_("That file is empty."))
    if len(table) > MAX_ROWS:
        raise HrError(_("That is more than %(n)s lines. Export one month at a time.") % {"n": MAX_ROWS})
    head = [cell.strip().lower() for cell in table[0]]
    who = next((head.index(name) for name in WHO if name in head), None)
    when = next((head.index(name) for name in WHEN if name in head), None)
    pair = (
        (head.index("date"), head.index("time")) if when is None and {"date", "time"} <= set(head) else None
    )
    if who is None or (when is None and pair is None):
        raise HrError(_("The first line has to name the columns: id, and either datetime, or date and time."))
    found = []
    for line, row in enumerate(table[1:], start=2):
        cells = [cell.strip() for cell in row] + [""] * len(head)
        stamp = cells[when] if pair is None else f"{cells[pair[0]]} {cells[pair[1]]}"
        found.append((line, cells[who], stamp))
    return found


@transaction.atomic
def import_punches(tenant, rows):
    """Keep every time, then work out the days they touch.

    A machine's log overlaps the last one it gave, so a time that is already here is
    passed over and not complained about. A line that cannot be read stops the file:
    half a month of attendance is worse than none, because nobody can see it is half.
    """
    with tenant_context(tenant):
        people = {}
        for person in Employee.objects.all():
            people[person.number.lower()] = person
        for person in Employee.objects.exclude(device_id=""):
            people[person.device_id.lower()] = person
        problems, unknown, wanted = [], {}, {}
        horizon = timezone.now() + timedelta(hours=1)
        for line, who, stamp in rows:
            person, at = people.get(who.lower()), _moment(stamp)
            if at is None:
                problems.append(
                    _("Line %(n)s: '%(what)s' is not a date and a time.") % {"n": line, "what": stamp}
                )
            elif at > horizon:
                problems.append(_("Line %(n)s is in the future.") % {"n": line})
            elif person is None:
                unknown[who] = unknown.get(who, 0) + 1
            else:
                wanted.setdefault(person, set()).add(at)
        if problems:
            raise HrError([*problems[:10], *([_("and more.")] if len(problems) > 10 else [])])
        added = days = 0
        for person, times in wanted.items():
            have = set(person.punches.filter(at__in=times).values_list("at", flat=True))
            fresh = times - have
            Punch.objects.bulk_create([Punch(tenant=tenant, employee=person, at=at) for at in fresh])
            added += len(fresh)
            touched = {timezone.localtime(at).date() for at in fresh}
            touched |= {day - timedelta(days=1) for day in touched}
            days += _rebuild(person, {day for day in touched if not _closed(person, day)})
        return {"added": added, "days": days, "people": len(wanted), "unknown": sorted(unknown.items())}


def _closed(employee, day):
    from .payroll import closed_month

    return closed_month(employee, day)


# ---------------------------------------------------------------------- overtime


@transaction.atomic
def settle_overtime(row, *, minutes, actor=None):
    """Agree to pay for some of it, all of it or none of it."""
    with tenant_context(row.tenant):
        row = Attendance.objects.select_for_update(of=("self",)).select_related("employee").get(pk=row.pk)
        refuse_own(row.employee, actor)
        _refuse_closed(row.employee, row.on_date)
        if not 0 <= minutes <= row.extra_minutes:
            raise HrError(_("They stayed %(n)s minutes after hours.") % {"n": row.extra_minutes})
        row.overtime_minutes, row.overtime_by = minutes, actor
        row.save(update_fields=["overtime_minutes", "overtime_by", "updated_at"])
        return row


def overtime_waiting():
    return Attendance.objects.filter(extra_minutes__gt=0, overtime_minutes__isnull=True)
