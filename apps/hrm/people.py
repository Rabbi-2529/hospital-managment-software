"""Joining, leaving, papers, and leave. The views only call this."""

import calendar
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.events import announce
from apps.core.tenancy import tenant_context
from apps.core.uploads import identify
from apps.masters.models import DocumentSeries
from apps.staff.models import Leave as ClinicLeave

from .models import (
    Contract,
    Employee,
    LeaveAdjustment,
    LeaveApplication,
    LeaveStatus,
    LeaveType,
    StaffDocument,
)

HALF = Decimal("0.5")


class HrError(ValidationError):
    """A refusal HR, or the person themselves, can act on."""


def refuse_own(employee, actor):
    """HR staff are on the payroll too. Their own pay is for somebody else to settle."""
    if actor is not None and employee.user_id == actor.pk:
        raise HrError(_("%(name)s: somebody else has to do this one.") % {"name": employee.full_name})


def _text(value, limit=200):
    return (value or "").strip()[:limit]


# --------------------------------------------------------------------- employees


@transaction.atomic
def hire(employee, *, actor=None):
    """Number an unsaved employee, unless they came with a number of their own."""
    with tenant_context(employee.tenant):
        employee.number = _text(employee.number, 30)
        while not employee.number:
            number = DocumentSeries.take("employee", tenant=employee.tenant, branch=employee.branch)
            # Numbers typed by hand may have got there first.
            if not Employee.objects.filter(number=number).exists():
                employee.number = number
        _check_person(employee)
        employee.save()
        return employee


@transaction.atomic
def change(employee):
    with tenant_context(employee.tenant):
        _check_person(employee)
        employee.save()
        return employee


def _check_person(employee):
    if employee.date_of_birth and employee.date_of_birth > employee.joined_on - timedelta(days=365 * 14):
        raise HrError(_("That date of birth makes them under fourteen when they joined."))
    if employee.confirmed_on and employee.confirmed_on < employee.joined_on:
        raise HrError(_("They cannot be confirmed before they joined."))
    if employee.manager_id and employee.manager_id == employee.pk:
        raise HrError(_("Nobody reports to themselves."))
    boss, seen = employee.manager, {employee.pk}
    while boss is not None:
        if boss.pk in seen:
            raise HrError(_("That would have two people reporting to each other."))
        seen.add(boss.pk)
        boss = boss.manager


def _checked(upload):
    """A scan or a PDF, named after what it is and not what it was called."""
    kind, extension = identify(upload)
    if kind == "dicom":
        raise HrError(_("That is not a document."))
    upload.name = f"paper{extension}"
    return upload


@transaction.atomic
def add_contract(employee, *, kind, starts_on, ends_on=None, terms="", file=None, actor=None):
    """Written and signed. From the day it starts they are employed on those terms."""
    if ends_on and ends_on < starts_on:
        raise HrError(_("It ends before it starts."))
    with tenant_context(employee.tenant):
        contract = Contract(
            tenant=employee.tenant,
            employee=employee,
            kind=kind,
            starts_on=starts_on,
            ends_on=ends_on,
            terms=(terms or "").strip(),
            added_by=actor,
        )
        if file:
            contract.file = _checked(file)
        contract.full_clean(exclude=["tenant"])
        contract.save()
        if starts_on <= timezone.localdate() and employee.kind != kind:
            employee.kind = kind
            employee.save(update_fields=["kind", "updated_at"])
        return contract


@transaction.atomic
def add_document(employee, *, title, kind, file, expires_on=None, actor=None):
    with tenant_context(employee.tenant):
        document = StaffDocument(
            tenant=employee.tenant,
            employee=employee,
            title=_text(title, 120),
            kind=kind,
            file=_checked(file),
            expires_on=expires_on,
            added_by=actor,
        )
        document.full_clean(exclude=["tenant"])
        document.save()
        return document


@transaction.atomic
def let_go(employee, *, left_on, kind, note="", actor=None):
    """Their last day. From the day after, they cannot sign in and are on no rota."""
    with tenant_context(employee.tenant):
        if employee.left_on:
            raise HrError(_("Their last day is recorded already."))
        if left_on < employee.joined_on:
            raise HrError(_("They had not joined yet."))
        employee.left_on, employee.exit_kind = left_on, kind
        employee.exit_note, employee.exited_by = _text(note, 250), actor
        employee.save()
        if employee.user_id:
            employee.user.roster_entries.filter(on_date__gt=left_on).delete()
        for application in employee.leave.standing().filter(from_date__gt=left_on):
            _close_leave(application, LeaveStatus.CANCELLED, _("They left."), actor)
        close_accounts(employee.tenant)
        return employee


@transaction.atomic
def take_back(employee, *, reason, actor=None):
    """It was a mistake, or they changed their mind before the day came."""
    if not _text(reason):
        raise HrError(_("Say why."))
    with tenant_context(employee.tenant):
        if not employee.left_on:
            raise HrError(_("They have not left."))
        employee.left_on, employee.exit_kind = None, ""
        employee.exit_note = _text(_("Came back: %(why)s") % {"why": _text(reason)}, 250)
        employee.save()
        if employee.user_id and not employee.user.is_active:
            employee.user.is_active = True
            employee.user.save(update_fields=["is_active"])
        return employee


def close_accounts(tenant):
    """Switch off the sign-in of everybody whose last day has passed. Returns how many."""
    with tenant_context(tenant):
        gone = Employee.objects.filter(left_on__lt=timezone.localdate(), user__is_active=True)
        count = 0
        for person in gone.select_related("user"):
            person.user.is_active = False
            person.user.save(update_fields=["is_active"])
            doctor = getattr(person.user, "doctor", None)
            if doctor and doctor.is_active:
                doctor.is_active = False
                doctor.save(update_fields=["is_active", "updated_at"])
            count += 1
        return count


# ------------------------------------------------------------------ leave balances


def entitlement(employee, leave_type, year):
    """This year's days, less the months before they joined."""
    if leave_type.for_gender and leave_type.for_gender != employee.gender:
        return Decimal(0)
    if employee.joined_on.year > year:
        return Decimal(0)
    whole = leave_type.days_per_year
    if employee.joined_on.year == year:
        months = 13 - employee.joined_on.month
        # To the nearest half day. Nobody can take 4.166 days off.
        return (whole * months / 12 * 2).quantize(Decimal(1)) / 2
    return whole


def balances(employee, year=None):
    """One row for each kind of leave they can take."""
    year = year or timezone.localdate().year
    used, waiting, moved = {}, {}, {}
    rows = employee.leave.filter(from_date__year=year).order_by()
    for status, bucket in ((LeaveStatus.APPROVED, used), (LeaveStatus.ASKED, waiting)):
        for row in rows.filter(status=status).values("leave_type_id").annotate(n=Sum("days")):
            bucket[row["leave_type_id"]] = Decimal(str(row["n"]))
    adjusted = employee.leave_adjustments.filter(year=year).order_by()
    for row in adjusted.values("leave_type_id").annotate(n=Sum("days")):
        moved[row["leave_type_id"]] = Decimal(str(row["n"]))
    found = []
    for kind in LeaveType.objects.active():
        given = entitlement(employee, kind, year)
        if kind.for_gender and kind.for_gender != employee.gender and not used.get(kind.pk):
            continue
        row = {
            "type": kind,
            "given": given,
            "moved": moved.get(kind.pk, Decimal(0)),
            "used": used.get(kind.pk, Decimal(0)),
            "waiting": waiting.get(kind.pk, Decimal(0)),
        }
        row["left"] = row["given"] + row["moved"] - row["used"]
        found.append(row)
    return found


def left_of(employee, leave_type, year):
    return next(
        (row["left"] for row in balances(employee, year) if row["type"].pk == leave_type.pk), Decimal(0)
    )


@transaction.atomic
def adjust(employee, *, leave_type, year, days, reason, actor=None):
    refuse_own(employee, actor)
    if not days:
        raise HrError(_("Enter how many days."))
    with tenant_context(employee.tenant):
        row = LeaveAdjustment(
            tenant=employee.tenant,
            employee=employee,
            leave_type=leave_type,
            year=year,
            days=days,
            reason=_text(reason),
            added_by=actor,
        )
        row.full_clean(exclude=["tenant"])
        row.save()
        return row


@transaction.atomic
def carry_over(tenant, year, *, actor=None):
    """Bring last year's unused days into this one, as far as each kind allows.

    Doing it twice changes nothing: the second time works out the same figure and puts
    it in the same row.
    """
    with tenant_context(tenant):
        count = 0
        kinds = [kind for kind in LeaveType.objects.active() if kind.carry_up_to]
        for employee in Employee.objects.here(date(year, 1, 1)):
            left = {row["type"].pk: row["left"] for row in balances(employee, year - 1)}
            for kind in kinds:
                days = min(left.get(kind.pk, Decimal(0)), kind.carry_up_to)
                if days > 0:
                    LeaveAdjustment.objects.update_or_create(
                        tenant=tenant,
                        employee=employee,
                        leave_type=kind,
                        year=year,
                        is_carried=True,
                        defaults={
                            "days": days,
                            "reason": str(_("Left over from %(year)s") % {"year": year - 1}),
                            "added_by": actor,
                        },
                    )
                    count += 1
        return count


# ----------------------------------------------------------------------- applying


def count_days(employee, leave_type, start, end):
    """Working days between two dates, or all of them for leave that counts every day."""
    from .timekeeping import MonthSheet

    if leave_type.counts_days_off:
        return Decimal((end - start).days + 1)
    sheet = MonthSheet([employee], start, end)
    return Decimal(
        sum(sheet.is_working_day(employee, start + timedelta(days=n)) for n in range((end - start).days + 1))
    )


@transaction.atomic
def apply_for_leave(
    employee, *, leave_type, from_date, to_date=None, is_half_day=False, reason="", actor=None
):
    with tenant_context(employee.tenant):
        employee = Employee.objects.select_for_update(of=("self",)).get(pk=employee.pk)
        to_date = from_date if is_half_day else to_date or from_date
        if to_date < from_date:
            raise HrError(_("It ends before it starts."))
        if from_date.year != to_date.year:
            raise HrError(_("Ask for the days in each year separately. Each year has its own balance."))
        if not (employee.works_on(from_date) and employee.works_on(to_date)):
            raise HrError(_("They do not work here on those days."))
        if leave_type.for_gender and leave_type.for_gender != employee.gender:
            raise HrError(_("%(kind)s is not for them.") % {"kind": leave_type})
        if not _text(reason):
            raise HrError(_("Say why."))
        clash = employee.leave.standing().touching(from_date, to_date).first()
        if clash:
            raise HrError(_("There is already leave on those days: %(leave)s.") % {"leave": clash})
        days = HALF if is_half_day else count_days(employee, leave_type, from_date, to_date)
        if not days:
            raise HrError(_("They are off on those days anyway."))
        if leave_type.is_paid:
            row = next(r for r in balances(employee, from_date.year) if r["type"].pk == leave_type.pk)
            free = row["left"] - row["waiting"]
            if days > free:
                raise HrError(
                    _("That is %(days)s days, and %(left)s are left. Use another kind for the rest.")
                    % {"days": days, "left": max(free, Decimal(0))}
                )
        application = LeaveApplication(
            tenant=employee.tenant,
            employee=employee,
            leave_type=leave_type,
            from_date=from_date,
            to_date=to_date,
            is_half_day=is_half_day,
            days=days,
            reason=_text(reason, 250),
            asked_by=actor,
        )
        application.full_clean(exclude=["tenant"])
        application.save()
        announce("leave_asked", application)
        return application


def may_decide(application, user):
    """HR, or the person they report to. Never the person asking."""
    own = getattr(user, "employee", None)
    if own is not None and own.pk == application.employee_id:
        return False
    if user.has_perm("hrm.approve_leaveapplication"):
        return True
    return own is not None and application.employee.manager_id == own.pk


def _close_leave(application, status, note, actor):
    application.status, application.decision_note = status, _text(str(note))
    application.decided_at, application.decided_by = timezone.now(), actor
    clinic, application.clinic_leave = application.clinic_leave, None
    application.save()
    if clinic is not None:
        clinic.delete()


@transaction.atomic
def decide_leave(application, *, approve, note="", actor=None):
    with tenant_context(application.tenant):
        application = (
            LeaveApplication.objects.select_for_update(of=("self",))
            .select_related("employee", "leave_type")
            .get(pk=application.pk)
        )
        if application.status != LeaveStatus.ASKED:
            raise HrError(_("That was decided already."))
        if actor is not None and not may_decide(application, actor):
            raise HrError(_("Somebody else has to decide this one."))
        if not approve:
            if not _text(note):
                raise HrError(_("Say why, so they know."))
            _close_leave(application, LeaveStatus.REFUSED, note, actor)
            announce("leave_decided", application, approved=False)
            return application
        employee = application.employee
        if application.leave_type.is_paid and application.days > left_of(
            employee, application.leave_type, application.from_date.year
        ):
            raise HrError(_("They no longer have that many days left."))
        _refuse_if_paid(employee, application.from_date, application.to_date)
        doctor = getattr(employee.user, "doctor", None) if employee.user_id else None
        if doctor is not None and not application.is_half_day:
            application.clinic_leave = ClinicLeave.objects.create(
                tenant=application.tenant,
                doctor=doctor,
                from_date=application.from_date,
                to_date=application.to_date,
                note=str(application.leave_type)[:200],
            )
        application.status, application.decision_note = LeaveStatus.APPROVED, _text(note)
        application.decided_at, application.decided_by = timezone.now(), actor
        application.save()
        announce("leave_decided", application, approved=True)
        return application


@transaction.atomic
def cancel_leave(application, *, reason="", actor=None):
    with tenant_context(application.tenant):
        application = LeaveApplication.objects.select_for_update(of=("self",)).get(pk=application.pk)
        if application.status not in (LeaveStatus.ASKED, LeaveStatus.APPROVED):
            raise HrError(_("That leave is not standing."))
        if application.status == LeaveStatus.APPROVED:
            _refuse_if_paid(application.employee, application.from_date, application.to_date)
        _close_leave(application, LeaveStatus.CANCELLED, reason, actor)
        return application


def _refuse_if_paid(employee, start, end):
    from .payroll import closed_month

    for day in (start, end):
        if closed_month(employee, day):
            raise HrError(
                _("The payroll for %(month)s is approved. Put it right on the next one.")
                % {"month": f"{day:%B %Y}"}
            )


def booked_patients(application):
    """Appointments a doctor already has on those days, so whoever approves it knows."""
    from apps.appointments.models import Appointment, AppointmentStatus

    doctor = getattr(application.employee.user, "doctor", None) if application.employee.user_id else None
    if doctor is None:
        return 0
    rows = Appointment.objects.filter(
        doctor=doctor,
        start_at__date__gte=application.from_date,
        start_at__date__lte=application.to_date,
        start_at__gte=timezone.now(),
    )
    return rows.exclude(status__in=[AppointmentStatus.CANCELLED, AppointmentStatus.NO_SHOW]).count()


def month_bounds(day):
    return day.replace(day=1), day.replace(day=calendar.monthrange(day.year, day.month)[1])


def ensure_default_leave_and_pay(tenant):
    """The leave the Labour Act gives and the usual shape of a salary, to start from."""
    from .models import HowMuch, PayItem, PayKind, SalaryStructure, StructureLine

    made = 0
    with tenant_context(tenant):
        for name, code, details in (
            (_("Casual leave"), "CL", {"days_per_year": 10}),
            (_("Sick leave"), "SL", {"days_per_year": 14}),
            (_("Earned leave"), "EL", {"days_per_year": 20, "carry_up_to": 40}),
            (
                _("Maternity leave"),
                "ML",
                {"days_per_year": 112, "counts_days_off": True, "for_gender": "female"},
            ),
            (_("Leave without pay"), "LWP", {"is_paid": False}),
        ):
            made += LeaveType.objects.get_or_create(
                tenant=tenant, code=code, defaults={"name": str(name), **details}
            )[1]
        if SalaryStructure.objects.exists():
            return made
        items = {}
        for name, code, kind in (
            (_("House rent"), "HRA", PayKind.EARNING),
            (_("Medical allowance"), "MED", PayKind.EARNING),
            (_("Transport allowance"), "TRN", PayKind.EARNING),
            (_("Provident fund"), "PF", PayKind.DEDUCTION),
            (_("Income tax"), "TAX", PayKind.DEDUCTION),
        ):
            items[code], created = PayItem.objects.get_or_create(
                tenant=tenant, code=code, defaults={"name": str(name), "kind": kind}
            )
            made += created
        structure = SalaryStructure.objects.create(tenant=tenant, name=str(_("Standard")), code="STD")
        for code, value in (("HRA", 50), ("MED", 10), ("TRN", 5)):
            StructureLine.objects.create(
                tenant=tenant, structure=structure, item=items[code], value=value, how=HowMuch.PERCENT
            )
        made += 1
    return made
