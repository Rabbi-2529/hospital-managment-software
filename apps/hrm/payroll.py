"""Salaries, loans, and the run at the end of the month.

A run is worked out again from scratch as often as anybody likes while it is a draft:
attendance is still being corrected then. Only the lines somebody typed in are kept.
Approving it fixes the figures, closes the month's attendance, and takes the month's
instalment off every loan.
"""

import calendar
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.numbered import ZERO, money
from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries, PaymentKind

from .models import (
    Employee,
    LineSource,
    Loan,
    LoanRepayment,
    LoanStatus,
    PayKind,
    PayrollRun,
    Payslip,
    PayslipLine,
    RunStatus,
    Salary,
    SalaryReason,
)
from .people import HrError, _text, month_bounds, refuse_own
from .timekeeping import MonthSheet


def closed_month(employee, day):
    """Whether their pay for that month has been approved."""
    return Payslip.objects.filter(
        employee=employee,
        run__month=day.replace(day=1),
        run__status__in=[RunStatus.APPROVED, RunStatus.PAID],
    ).exists()


# ---------------------------------------------------------------------- salaries


@transaction.atomic
def set_salary(employee, *, structure, starts_on, basic=None, percent=None, reason="", note="", actor=None):
    """Their pay from a day on: an amount, or a percentage on top of what it is now."""
    refuse_own(employee, actor)
    with tenant_context(employee.tenant):
        now = employee.salary_on(starts_on)
        if (basic is None) == (percent is None):
            raise HrError(_("Enter the new basic, or a percentage to add to it. Not both."))
        if percent is not None:
            if now is None:
                raise HrError(_("They have no salary yet to add a percentage to."))
            basic = money(now.basic * (100 + percent) / 100)
        if basic <= 0:
            raise HrError(_("The basic has to be more than nought."))
        if starts_on < employee.joined_on:
            raise HrError(_("They had not joined yet."))
        if closed_month(employee, starts_on):
            raise HrError(
                _("The payroll for %(month)s is approved. Start it the month after.")
                % {"month": f"{starts_on:%B %Y}"}
            )
        first = not employee.salaries.exists()
        row, _made = Salary.objects.update_or_create(
            tenant=employee.tenant,
            employee=employee,
            starts_on=starts_on,
            defaults={
                "structure": structure,
                "basic": money(basic),
                "reason": reason or (SalaryReason.START if first else SalaryReason.INCREMENT),
                "note": _text(note),
                "set_by": actor,
            },
        )
        return row


# ------------------------------------------------------------------------- loans


@transaction.atomic
def ask_for_loan(employee, *, kind, amount, instalment, first_month, reason, actor=None):
    with tenant_context(employee.tenant):
        if not employee.works_on(timezone.localdate()):
            raise HrError(_("They do not work here."))
        if amount <= 0 or not 0 < instalment <= amount:
            raise HrError(_("The instalment has to be more than nought and no more than the loan."))
        first_month = first_month.replace(day=1)
        if first_month < timezone.localdate().replace(day=1):
            raise HrError(_("That month has passed."))
        loan = Loan(
            tenant=employee.tenant,
            employee=employee,
            kind=kind,
            amount=money(amount),
            instalment=money(instalment),
            first_month=first_month,
            reason=_text(reason),
            asked_by=actor,
            number=DocumentSeries.take("staff_loan", tenant=employee.tenant, branch=employee.branch),
        )
        loan.full_clean(exclude=["tenant"])
        loan.save()
        return loan


def _lock_loan(loan, status):
    loan = Loan.objects.select_for_update(of=("self",)).get(pk=loan.pk)
    if loan.status != status:
        raise HrError(_("That loan has moved on since this page was opened."))
    return loan


@transaction.atomic
def decide_loan(loan, *, approve, note="", actor=None):
    with tenant_context(loan.tenant):
        loan = _lock_loan(loan, LoanStatus.ASKED)
        if actor is not None and actor.pk in (loan.asked_by_id, loan.employee.user_id):
            raise HrError(_("Somebody else has to approve it."))
        if not approve and not _text(note):
            raise HrError(_("Say why, so they know."))
        loan.status = LoanStatus.APPROVED if approve else LoanStatus.REFUSED
        loan.decided_by, loan.decided_at, loan.decision_note = actor, timezone.now(), _text(note)
        loan.save()
        return loan


def _check_mode(mode, reference):
    if mode.kind == PaymentKind.CREDIT:
        raise HrError(_("That is not a way of paying anybody."))
    if mode.needs_reference and not _text(reference):
        raise HrError(_("%(mode)s needs its number.") % {"mode": mode})


@transaction.atomic
def give_loan(loan, *, mode, reference="", given_on=None, actor=None):
    with tenant_context(loan.tenant):
        loan = _lock_loan(loan, LoanStatus.APPROVED)
        _check_mode(mode, reference)
        loan.status, loan.mode, loan.reference = LoanStatus.GIVEN, mode, _text(reference, 60)
        loan.given_on, loan.given_by = given_on or timezone.localdate(), actor
        loan.save()
        return loan


@transaction.atomic
def repay(loan, *, amount, paid_on=None, note="", actor=None, payslip=None):
    """Paid back in hand, or off a payslip."""
    with tenant_context(loan.tenant):
        loan = _lock_loan(loan, LoanStatus.GIVEN)
        amount = money(amount)
        if not ZERO < amount <= loan.left:
            raise HrError(_("%(left)s is still owed.") % {"left": loan.left})
        row = LoanRepayment.objects.create(
            tenant=loan.tenant,
            loan=loan,
            payslip=payslip,
            amount=amount,
            paid_on=paid_on or timezone.localdate(),
            note=_text(note),
            added_by=actor,
        )
        if not loan.left:
            loan.status = LoanStatus.SETTLED
            loan.save(update_fields=["status", "updated_at"])
        return row


# ----------------------------------------------------------------------- the run


def _lock_run(run, *statuses):
    run = PayrollRun.objects.select_for_update(of=("self",)).get(pk=run.pk)
    if run.status not in statuses:
        raise HrError(_("That payroll is %(state)s.") % {"state": run.get_status_display().lower()})
    return run


@transaction.atomic
def start_run(*, branch, month, actor=None):
    """Make a payslip for everybody at the branch who worked any of that month."""
    with tenant_context(branch.tenant):
        month = month.replace(day=1)
        if month > timezone.localdate():
            raise HrError(_("That month has not started."))
        if PayrollRun.objects.filter(branch=branch, month=month).exists():
            raise HrError(_("There is already a payroll for that month. Open it and work it out again."))
        run = PayrollRun.objects.create(
            tenant=branch.tenant,
            branch=branch,
            month=month,
            made_by=actor,
            number=DocumentSeries.take("payroll", tenant=branch.tenant, branch=branch),
        )
        work_out(run)
        return PayrollRun.objects.get(pk=run.pk)


def people_of(run):
    start, end = month_bounds(run.month)
    return (
        Employee.objects.filter(branch=run.branch)
        .between(start, end)
        .select_related("designation", "department", "mode")
        .prefetch_related("salaries__structure__lines__item", "loans__repayments")
    )


def without_salary(run):
    """Who was there and would go unpaid, because nobody has said what they earn."""
    _start, end = month_bounds(run.month)
    return [p for p in people_of(run) if not any(s.starts_on <= end for s in p.salaries.all())]


@transaction.atomic
def work_out(run):
    """Every payslip again, from the attendance, leave, overtime and loans as they are now."""
    with tenant_context(run.tenant):
        run = _lock_run(run, RunStatus.DRAFT)
        start, end = month_bounds(run.month)
        people = list(people_of(run))
        sheet = MonthSheet(people, start, end)
        hand = {
            slip.employee_id: list(
                slip.lines.filter(source=LineSource.HAND).values("label", "kind", "amount")
            )
            for slip in run.slips.all()
        }
        run.slips.all().delete()
        for person in people:
            _make_slip(run, person, sheet, start, end, hand.get(person.pk, ()))
        run.worked_out_at = timezone.now()
        run.save(update_fields=["worked_out_at", "updated_at"])
        return run


def _segments(person, start, end):
    """[(salary, days)] for the part of the month they worked under each."""
    first, last = max(start, person.joined_on), min(end, person.left_on or end)
    rows = sorted(person.salaries.all(), key=lambda row: row.starts_on)
    found = []
    for index, row in enumerate(rows):
        following = rows[index + 1].starts_on if index + 1 < len(rows) else None
        begins = max(first, row.starts_on)
        ends = min(last, following - timedelta(days=1)) if following else last
        if begins <= ends:
            found.append((row, (ends - begins).days + 1))
    return found


def _make_slip(run, person, sheet, start, end, hand):
    segments = _segments(person, start, end)
    if not segments:
        return None
    in_month = calendar.monthrange(start.year, start.month)[1]
    month = sheet.person(person)
    added, off = {}, {}
    for salary, days in segments:
        share = Decimal(days) / in_month
        added[_("Basic")] = added.get(_("Basic"), ZERO) + salary.basic * share
        for item, amount in salary.parts(PayKind.EARNING):
            added[item.name] = added.get(item.name, ZERO) + amount * share
        for item, amount in salary.parts(PayKind.DEDUCTION):
            off[item.name] = off.get(item.name, ZERO) + amount * share
    last = segments[-1][0]
    lines = [
        (str(label), PayKind.EARNING, money(amount), LineSource.SALARY, None)
        for label, amount in added.items()
    ]
    structure = last.structure
    if month["overtime"] and structure.pays_overtime:
        hourly = last.basic / structure.hours_per_month * structure.overtime_times
        pay = money(Decimal(month["overtime"]) / 60 * hourly)
        lines.append((str(_("Overtime")), PayKind.EARNING, pay, LineSource.OVERTIME, None))
    lines += [(row["label"], row["kind"], row["amount"], LineSource.HAND, None) for row in hand]
    left = sum((row[2] for row in lines if row[1] == PayKind.EARNING), ZERO)
    left -= sum((row[2] for row in lines if row[1] == PayKind.DEDUCTION), ZERO)

    def take(label, amount, source, loan=None):
        # No more than there is. Nobody goes home owing the hospital for turning up.
        nonlocal left
        amount = min(money(amount), max(left, ZERO))
        if amount > 0:
            left -= amount
            lines.append((str(label)[:120], PayKind.DEDUCTION, amount, source, loan))

    if month["unpaid"]:
        label = _("%(n)s days without pay") % {"n": month["unpaid"].normalize()}
        take(label, month["unpaid"] * last.gross / in_month, LineSource.UNPAID)
    for label, amount in off.items():
        take(label, amount, LineSource.SALARY)
    going = person.left_on is not None and person.left_on <= end
    for loan in person.loans.all():
        if loan.status == LoanStatus.GIVEN and loan.first_month <= start:
            # Their last salary is the last chance to get it back.
            wanted = loan.left if going else min(loan.instalment, loan.left)
            take(f"{loan.get_kind_display()} {loan.number}", wanted, LineSource.LOAN, loan)
    slip = Payslip.objects.create(
        tenant=run.tenant,
        run=run,
        employee=person,
        designation=str(person.designation or ""),
        department=str(person.department or ""),
        bank_name=person.bank_name,
        bank_account=person.bank_account,
        mode=person.mode,
        days_in_month=in_month,
        days_employed=sum(days for _salary, days in segments),
        days_unpaid=month["unpaid"],
        overtime_minutes=month["overtime"] if structure.pays_overtime else 0,
    )
    for label, kind, amount, source, loan in lines:
        PayslipLine.objects.create(
            tenant=run.tenant, payslip=slip, label=label, kind=kind, amount=amount, source=source, loan=loan
        )
    _add_up(slip)
    return slip


def _add_up(slip):
    sums = {row["kind"]: row["n"] for row in slip.lines.order_by().values("kind").annotate(n=Sum("amount"))}
    slip.earned, slip.taken_off = money(sums.get(PayKind.EARNING)), money(sums.get(PayKind.DEDUCTION))
    slip.net = slip.earned - slip.taken_off
    slip.save(update_fields=["earned", "taken_off", "net", "updated_at"])
    return slip


@transaction.atomic
def add_line(slip, *, label, kind, amount):
    """A festival bonus, a fine, leave paid out: whatever the sums cannot know."""
    if not _text(label, 120) or amount <= 0:
        raise HrError(_("Say what it is for, and how much."))
    with tenant_context(slip.tenant):
        _lock_run(slip.run, RunStatus.DRAFT)
        line = PayslipLine.objects.create(
            tenant=slip.tenant,
            payslip=slip,
            label=_text(label, 120),
            kind=kind,
            amount=money(amount),
            source=LineSource.HAND,
        )
        _add_up(slip)
        return line


@transaction.atomic
def drop_line(slip, line_id):
    with tenant_context(slip.tenant):
        _lock_run(slip.run, RunStatus.DRAFT)
        gone, _rows = slip.lines.filter(pk=line_id, source=LineSource.HAND).delete()
        if not gone:
            raise HrError(_("Only a line that was typed in can be taken off."))
        return _add_up(slip)


@transaction.atomic
def approve_run(run, *, actor=None):
    with tenant_context(run.tenant):
        run = _lock_run(run, RunStatus.DRAFT)
        slips = list(run.slips.select_related("employee").prefetch_related("lines__loan"))
        if not slips:
            raise HrError(_("There is nobody on it."))
        short = [slip.employee.full_name for slip in slips if slip.net < 0]
        if short:
            raise HrError(_("More is taken off than was earned for: %(who)s.") % {"who": ", ".join(short)})
        for slip in slips:
            slip.number = DocumentSeries.take("payslip", tenant=run.tenant, branch=run.branch)
            slip.save(update_fields=["number", "updated_at"])
            for line in slip.lines.all():
                if line.loan_id:
                    try:
                        repay(line.loan, amount=line.amount, payslip=slip, actor=actor)
                    except HrError:
                        raise HrError(
                            _("%(loan)s has changed since this was worked out. Work it out again.")
                            % {"loan": line.loan}
                        ) from None
        run.status, run.approved_by, run.approved_at = RunStatus.APPROVED, actor, timezone.now()
        run.save()
        return run


@transaction.atomic
def send_back(run):
    """Open it again to put something right. Not once anybody has been paid."""
    with tenant_context(run.tenant):
        run = _lock_run(run, RunStatus.APPROVED)
        if run.slips.filter(paid_on__isnull=False).exists():
            raise HrError(_("Some of it has been paid. Put it right on next month's."))
        for row in LoanRepayment.objects.filter(payslip__run=run).select_related("loan"):
            loan = row.loan
            row.delete()
            if loan.status == LoanStatus.SETTLED:
                loan.status = LoanStatus.GIVEN
                loan.save(update_fields=["status", "updated_at"])
        # The numbers are used up, like a spoilt cheque.
        run.slips.update(number="")
        run.status, run.approved_by, run.approved_at = RunStatus.DRAFT, None, None
        run.save()
        return run


@transaction.atomic
def pay(run, *, slips, mode, reference="", paid_on=None, actor=None):
    """Record these payslips as paid. Returns how many, and how much."""
    with tenant_context(run.tenant):
        run = _lock_run(run, RunStatus.APPROVED)
        _check_mode(mode, reference)
        paid_on = paid_on or timezone.localdate()
        if paid_on > timezone.localdate():
            raise HrError(_("That is in the future."))
        rows = list(run.slips.filter(pk__in=slips, paid_on__isnull=True))
        if not rows:
            raise HrError(_("Tick who was paid."))
        for slip in rows:
            slip.mode, slip.reference = mode, _text(reference, 60)
            slip.paid_on, slip.paid_by = paid_on, actor
            slip.save()
        if not run.slips.filter(paid_on__isnull=True).exists():
            run.status = RunStatus.PAID
            run.save(update_fields=["status", "updated_at"])
        return len(rows), money(sum(slip.net for slip in rows))


def totals(run):
    sums = run.slips.aggregate(earned=Sum("earned"), taken_off=Sum("taken_off"), net=Sum("net"))
    return {name: money(value) for name, value in sums.items()}


# ----------------------------------------------------------------------- reports


def by_month(branch=None, months=12):
    """What salaries came to, month by month, from the runs that were approved."""
    today = timezone.localdate()
    back = today.year * 12 + today.month - 1 - (months - 1)
    runs = PayrollRun.objects.exclude(status=RunStatus.DRAFT).filter(
        month__gte=date(back // 12, back % 12 + 1, 1)
    )
    if branch is not None:
        runs = runs.filter(branch=branch)
    rows = (
        Payslip.objects.filter(run__in=runs)
        .order_by()
        .values("run__month")
        .annotate(earned=Sum("earned"), taken_off=Sum("taken_off"), net=Sum("net"))
        .order_by("-run__month")
    )
    return [
        {"month": row["run__month"], **{name: money(row[name]) for name in ("earned", "taken_off", "net")}}
        for row in rows
    ]
