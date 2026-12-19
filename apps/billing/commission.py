"""What doctors earn on the work they do and the work they send.

Worked out when a bill is issued, from the rules in force on the day of the work, and
kept: a rule changed next month does not change what was earned this month. It becomes
payable once the bill itself has been paid.

A rule about one particular service beats a general one. A doctor who does a test on
their own patient is paid for doing it, not for that and for referring it as well.

Work inside a package earns on its list price. The package is a deal between the
hospital and the patient, and the surgeon was not asked.
"""

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries, PaymentKind
from apps.staff.models import CommissionBasis, CommissionMethod, CommissionRule

from .models import CommissionEntry, CommissionPayout, LineKind, money

#: Work a doctor gives in person, which the "consultations" rule covers.
SEEN_BY = (LineKind.CONSULTATION, LineKind.EMERGENCY, LineKind.VISIT)
#: Work somebody else does because a doctor asked for it.
SENT_FOR = (LineKind.LAB, LineKind.IMAGING)


def _rule_for(rules, line, doctor_id, general):
    mine = [rule for rule in rules if rule.doctor_id == doctor_id and rule.applies_on(line.charged_on)]
    for rule in mine:
        if rule.basis == CommissionBasis.SERVICE and line.service_id and rule.service_id == line.service_id:
            return rule
    return next((rule for rule in mine if rule.basis == general), None)


def earn(bill):
    """Write down what each line of a newly issued bill earned, and for whom."""
    lines = list(bill.lines.standing())
    doctors = {pk for line in lines for pk in (line.doctor_id, line.referrer_id) if pk}
    rules = list(CommissionRule.objects.filter(doctor__in=doctors, is_active=True).order_by("-valid_from"))
    if not rules:
        return
    for line in lines:
        base = line.net + line.covered
        if base <= 0:
            continue
        general = CommissionBasis.CONSULTATION if line.kind in SEEN_BY else None
        done_by = line.doctor_id and _rule_for(rules, line, line.doctor_id, general)
        if done_by:
            _write(bill, line, line.doctor, done_by, base)
        if line.referrer_id and line.referrer_id != line.doctor_id:
            general = CommissionBasis.REFERRAL if line.kind in SENT_FOR else None
            sent_by = _rule_for(rules, line, line.referrer_id, general)
            if sent_by:
                _write(bill, line, line.referrer, sent_by, base)


def _write(bill, line, doctor, rule, base):
    amount = rule.amount_on(base)
    if rule.method == CommissionMethod.FLAT:
        amount *= line.quantity
    CommissionEntry.objects.create(
        tenant=bill.tenant,
        doctor=doctor,
        bill=bill,
        line=line,
        rule=str(rule)[:120],
        base=base,
        amount=money(amount),
        earned_on=timezone.localtime(bill.issued_at).date(),
    )


def take_back_part(line, credited):
    """Some of a line was credited, so the same share of its commission goes back."""
    if not line.amount:
        return
    owing = line.commission.values("doctor", "rule").annotate(total=Sum("amount")).filter(total__gt=0)
    for row in owing:
        _reverse(line, row, money(row["total"]) * credited / (line.amount - line.credited + credited))


def _reverse(line, row, amount):
    CommissionEntry.objects.create(
        tenant=line.tenant,
        doctor_id=row["doctor"],
        bill=line.bill,
        line=line,
        rule=row["rule"],
        base=money(0),
        amount=-money(amount),
    )


def take_back(bill):
    """The bill is being undone. What was not paid yet goes; what was is owed back."""
    bill.commission.unpaid().delete()
    for line in bill.lines.filter(commission__isnull=False).distinct():
        totals = line.commission.values("doctor", "rule").annotate(total=Sum("amount"))
        for row in totals.filter(total__gt=0):
            _reverse(line, row, row["total"])


def statement(doctor):
    """What can be paid to a doctor today, and what is waiting for the patient to pay."""
    rows = CommissionEntry.objects.filter(doctor=doctor).unpaid().select_related("bill__patient", "line")
    ready = list(rows.ready())
    keys = {entry.pk for entry in ready}
    waiting = [entry for entry in rows if entry.pk not in keys]
    return {
        "ready": ready,
        "waiting": waiting,
        "payable": money(sum(entry.amount for entry in ready)),
        "held": money(sum(entry.amount for entry in waiting)),
    }


def owed_to_doctors():
    """Every doctor with commission not yet paid, most owed first."""
    found = {}
    entries = CommissionEntry.objects.unpaid().select_related("doctor__user", "bill")
    for entry in entries:
        row = found.setdefault(entry.doctor, {"doctor": entry.doctor, "payable": money(0), "held": money(0)})
        is_ready = entry.bill.due <= 0 and entry.bill.payer_due <= 0
        row["payable" if is_ready else "held"] += entry.amount
    return sorted(found.values(), key=lambda row: -row["payable"])


@transaction.atomic
def pay(doctor, *, mode, reference="", paid_on=None, expected=None, actor=None):
    """Pay a doctor everything that is ready, in one go."""
    from .charges import BillingError

    with tenant_context(doctor.tenant):
        ready = list(CommissionEntry.objects.select_for_update(of=("self",)).filter(doctor=doctor).ready())
        total = money(sum(entry.amount for entry in ready))
        if total <= 0:
            raise BillingError(_("There is nothing to pay them yet."))
        if expected is not None and money(expected) != total:
            raise BillingError(
                _("It is now %(now)s, not %(was)s. Look at the list again.")
                % {"now": total, "was": money(expected)}
            )
        if mode is None or mode.kind == PaymentKind.CREDIT:
            raise BillingError(_("Choose how they are being paid."))
        if mode.needs_reference and not (reference or "").strip():
            raise BillingError(_("%(mode)s needs a transaction number.") % {"mode": mode})
        payout = CommissionPayout.objects.create(
            tenant=doctor.tenant,
            number=DocumentSeries.take("commission", tenant=doctor.tenant),
            doctor=doctor,
            amount=total,
            mode=mode,
            reference=(reference or "").strip()[:60],
            paid_on=paid_on or timezone.localdate(),
            paid_by=actor,
        )
        CommissionEntry.objects.filter(pk__in=[entry.pk for entry in ready]).update(payout=payout)
        return payout
