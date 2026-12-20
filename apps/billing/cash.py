"""Money in, money out, and whose drawer it went through.

Nobody takes a payment without an open counter. That is the whole of the control: at the
end of the day each drawer has one name on it, and a figure it ought to hold.
"""

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.events import announce
from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries, PaymentKind
from apps.pharmacy.models import Sale, SaleReturn
from apps.pharmacy.reports import money_by_mode

from . import ledger
from .charges import BillingError
from .models import (
    BillKind,
    CashMove,
    CashShift,
    DepositUse,
    Receipt,
    ReceiptKind,
    ReceiptPart,
    Refund,
    RefundStatus,
    money,
)

# --------------------------------------------------------------------- counters


def current_shift(user):
    return CashShift.objects.filter(user=user, closed_at__isnull=True).first()


def _need_shift(user):
    shift = current_shift(user) if user is not None else None
    if shift is None:
        raise BillingError(_("Open your counter first, so the money is counted against it."))
    return shift


@transaction.atomic
def open_shift(*, user, branch, opening_cash=0, counter=""):
    with tenant_context(branch.tenant):
        if current_shift(user) is not None:
            raise BillingError(_("Your counter is already open."))
        return CashShift.objects.create(
            tenant=branch.tenant,
            number=DocumentSeries.take("cash_shift", tenant=branch.tenant, branch=branch),
            branch=branch,
            user=user,
            counter=(counter or "").strip()[:60],
            opening_cash=money(opening_cash),
        )


@transaction.atomic
def move_cash(shift, *, amount, reason, actor=None):
    """Cash to the bank, or more change brought over. Below nought for money taken out."""
    if not (reason or "").strip():
        raise BillingError(_("Say what it is for."))
    with tenant_context(shift.tenant):
        shift = CashShift.objects.select_for_update(of=("self",)).get(pk=shift.pk)
        if not shift.is_open:
            raise BillingError(_("That counter is closed."))
        amount = money(amount)
        if not amount:
            raise BillingError(_("Enter how much."))
        if amount < 0 and -amount > shift_figures(shift)["expected"]:
            raise BillingError(_("The drawer does not hold that much."))
        return CashMove.objects.create(
            tenant=shift.tenant, shift=shift, amount=amount, reason=reason.strip()[:200], moved_by=actor
        )


def shift_figures(shift):
    """What went through one drawer, by way of paying, and the cash it should hold.

    Medicines the same person sold at the pharmacy till while the counter was open are in
    here too. It is one drawer whichever screen the sale was rung up on.
    """
    until = shift.closed_at or timezone.now()
    window = {"admission__isnull": True, "total__gt": 0, "mode__isnull": False}
    sales = Sale.objects.filter(
        sold_by=shift.user, sold_at__gte=shift.opened_at, sold_at__lte=until, **window
    ).exclude(mode__kind=PaymentKind.CREDIT)
    returns = SaleReturn.objects.filter(
        returned_by=shift.user,
        returned_at__gte=shift.opened_at,
        returned_at__lte=until,
        mode__isnull=False,
    ).exclude(mode__kind=PaymentKind.CREDIT)
    parts = ReceiptPart.objects.filter(receipt__shift=shift, receipt__voided_at__isnull=True)

    rows = {}

    def put(name, kind, column, amount):
        line = rows.setdefault(name, {"mode": name, "kind": kind, "taken": money(0), "paid_out": money(0)})
        line[column] += money(amount)

    def add(queryset, column, field="amount", mode="mode"):
        totals = queryset.order_by().values(f"{mode}__name", f"{mode}__kind").annotate(n=Sum(field))
        for row in totals:
            put(row[f"{mode}__name"], row[f"{mode}__kind"], column, row["n"])

    add(parts, "taken")
    # Dues a shop customer brought in at the pharmacy go in the same drawer.
    add(shift.due_payments.all(), "taken")
    # A till sale paid half in cash and half by bKash goes in two rows.
    for row in money_by_mode(sales):
        if row["kind"] != PaymentKind.CREDIT:
            put(row["mode"], row["kind"], "taken", row["amount"])
    add(shift.refunds.filter(status=RefundStatus.PAID), "paid_out")
    add(returns, "paid_out", "refund")
    table = sorted(rows.values(), key=lambda row: (row["kind"] != PaymentKind.CASH, row["mode"]))
    for row in table:
        row["net"] = money(row["taken"] - row["paid_out"])
    moved = money(sum(move.amount for move in shift.moves.all()))
    cash = money(sum(row["net"] for row in table if row["kind"] == PaymentKind.CASH))
    return {
        "rows": table,
        "taken": money(sum(row["taken"] for row in table)),
        "paid_out": money(sum(row["paid_out"] for row in table)),
        "cash": cash,
        "moved": moved,
        "pharmacy": money(sales.aggregate(n=Sum("total"))["n"]),
        "expected": money(shift.opening_cash + cash + moved),
    }


@transaction.atomic
def close_shift(shift, *, counted, note="", handed_to="", actor=None):
    """Count the drawer. A difference is allowed; a difference without a reason is not."""
    with tenant_context(shift.tenant):
        shift = CashShift.objects.select_for_update(of=("self",)).get(pk=shift.pk)
        if not shift.is_open:
            raise BillingError(_("That counter is already closed."))
        shift.closed_at = timezone.now()
        shift.expected_cash = shift_figures(shift)["expected"]
        shift.counted_cash = money(counted)
        shift.note = (note or "").strip()[:250]
        shift.handed_to = (handed_to or "").strip()[:120]
        if shift.difference and not shift.note:
            raise BillingError(
                _("The drawer should hold %(expected)s. Count it again, or write why it differs.")
                % {"expected": shift.expected_cash}
            )
        shift.save()
        return shift


@transaction.atomic
def check_shift(shift, *, actor):
    """Somebody else has looked at the count and has the money."""
    with tenant_context(shift.tenant):
        shift = CashShift.objects.select_for_update(of=("self",)).get(pk=shift.pk)
        if shift.is_open or shift.checked_at:
            raise BillingError(_("That counter is still open, or was checked already."))
        if shift.user_id == actor.pk:
            raise BillingError(_("Somebody else has to check your counter."))
        shift.checked_at, shift.checked_by = timezone.now(), actor
        shift.save(update_fields=["checked_at", "checked_by", "updated_at"])
        return shift


# --------------------------------------------------------------------- receipts


def _check_parts(parts):
    parts = [part for part in parts if part.get("amount")]
    if not parts:
        raise BillingError(_("Enter how much they are paying."))
    for part in parts:
        mode = part["mode"]
        if mode is None or mode.kind == PaymentKind.CREDIT:
            raise BillingError(_("Choose how they are paying. On credit is not a payment."))
        if money(part["amount"]) <= 0:
            raise BillingError(_("Enter how much they are paying."))
        if mode.needs_reference and not (part.get("reference") or "").strip():
            raise BillingError(_("%(mode)s needs a transaction number.") % {"mode": mode})
    return parts


def _take(*, patient, branch, kind, series, parts, actor, online=False, **rest):
    shift, parts = None if online else _need_shift(actor), _check_parts(parts)
    receipt = Receipt.objects.create(
        tenant=patient.tenant,
        number=DocumentSeries.take(series, tenant=patient.tenant, branch=branch),
        kind=kind,
        patient=patient,
        branch=branch,
        amount=money(sum(money(part["amount"]) for part in parts)),
        taken_by=actor,
        shift=shift,
        **rest,
    )
    for part in parts:
        ReceiptPart.objects.create(
            tenant=patient.tenant,
            receipt=receipt,
            mode=part["mode"],
            amount=money(part["amount"]),
            reference=(part.get("reference") or "").strip()[:60],
        )
    announce("payment_taken", receipt)
    return receipt


@transaction.atomic
def take_payment(bill, parts, *, paid_by_name="", note="", actor=None):
    """Take money for a bill. A draft is issued first: nobody pays for a changing figure."""
    with tenant_context(bill.tenant):
        bill = ledger.issue(bill, actor=actor)
        total = money(sum(money(part.get("amount")) for part in parts))
        if bill.due <= 0:
            raise BillingError(_("The patient owes nothing on that bill."))
        if total > bill.due:
            raise BillingError(
                _("They owe %(due)s. Anything more should be taken as a deposit.") % {"due": bill.due}
            )
        receipt = _take(
            patient=bill.patient,
            branch=bill.branch,
            kind=ReceiptKind.PAYMENT,
            series="receipt",
            parts=parts,
            actor=actor,
            bill=bill,
            paid_by_name=(paid_by_name or "").strip()[:120],
            note=(note or "").strip()[:200],
        )
        ledger.refresh(bill)
        return receipt


@transaction.atomic
def take_deposit(patient, parts, *, branch, admission=None, paid_by_name="", note="", actor=None):
    """Money before there is a bill to pay: on admission, or towards an operation."""
    with tenant_context(patient.tenant):
        if admission is not None and admission.patient_id != patient.pk:
            raise BillingError(_("That admission is somebody else's."))
        return _take(
            patient=patient,
            branch=branch,
            kind=ReceiptKind.DEPOSIT,
            series="deposit",
            parts=parts,
            actor=actor,
            admission=admission,
            paid_by_name=(paid_by_name or "").strip()[:120],
            note=(note or "").strip()[:200],
        )


@transaction.atomic
def take_online(*, patient, amount, mode, reference, bill=None, branch=None, note=""):
    """Money a gateway says it has. It is in the bank already, so it is never refused.

    What the bill no longer needs, because somebody paid at the counter in the meantime, is
    held as a deposit. Returns the receipts, the one for the bill first.
    """
    with tenant_context(patient.tenant):
        left, made = money(amount), []
        if bill is not None:
            bill = ledger.refresh(ledger.lock_bill(bill))
            branch, now = bill.branch, min(left, bill.due) if not bill.is_draft else money(0)
            if now > 0:
                made.append(
                    _take(
                        patient=bill.patient,
                        branch=branch,
                        kind=ReceiptKind.PAYMENT,
                        series="receipt",
                        parts=[{"mode": mode, "amount": now, "reference": reference}],
                        actor=None,
                        online=True,
                        bill=bill,
                        note=note,
                    )
                )
                left = money(left - now)
                ledger.refresh(bill)
        if left > 0:
            made.append(
                _take(
                    patient=patient,
                    branch=branch or patient.branch,
                    kind=ReceiptKind.DEPOSIT,
                    series="deposit",
                    parts=[{"mode": mode, "amount": left, "reference": reference}],
                    actor=None,
                    online=True,
                    note=note,
                )
            )
        return made


def deposits_held(patient, admission=None):
    """Deposits with something left in them. Those for this stay come first."""
    rows = Receipt.objects.deposits().filter(patient=patient).prefetch_related("uses", "refunds")
    if admission is not None:
        rows = rows.filter(admission=admission)
    return [row for row in rows.order_by("taken_at") if row.left > 0]


@transaction.atomic
def use_deposits(bill, *, only_for_stay=False, actor=None):
    """Put what is held towards this bill, oldest first. Returns how much was used."""
    with tenant_context(bill.tenant):
        bill = ledger.refresh(ledger.lock_bill(bill))
        if not bill.is_issued:
            raise BillingError(_("Issue the bill first."))
        held = deposits_held(bill.patient, bill.admission if only_for_stay else None)
        held.sort(key=lambda row: row.admission_id != bill.admission_id)
        owed, used = bill.due, money(0)
        for deposit in held:
            amount = min(deposit.left, owed - used)
            if amount <= 0:
                break
            DepositUse.objects.create(
                tenant=bill.tenant, deposit=deposit, bill=bill, amount=amount, used_by=actor
            )
            used += amount
        if not used and not only_for_stay:
            raise BillingError(_("There is no deposit to use."))
        ledger.refresh(bill)
        return used


@transaction.atomic
def void_receipt(receipt, *, reason, actor=None):
    """It was typed in wrongly. Only while the drawer it went into is still open."""
    if not (reason or "").strip():
        raise BillingError(_("Say why it is being struck out."))
    with tenant_context(receipt.tenant):
        receipt = Receipt.objects.select_for_update(of=("self",)).select_related("shift").get(pk=receipt.pk)
        if receipt.voided_at:
            raise BillingError(_("That receipt is already struck out."))
        if receipt.shift is None:
            raise BillingError(_("That was paid online, so it was not typed in. Make a refund instead."))
        if not receipt.shift.is_open:
            raise BillingError(_("That counter has been closed and counted. Make a refund instead."))
        if receipt.used or receipt.refunded:
            raise BillingError(_("Some of it has been used already."))
        receipt.voided_at, receipt.voided_by = timezone.now(), actor
        receipt.void_reason = reason.strip()[:200]
        receipt.save(update_fields=["voided_at", "voided_by", "void_reason", "updated_at"])
        if receipt.bill_id:
            bill = ledger.refresh(ledger.lock_bill(receipt.bill))
            _hold_them(bill, receipt)
        return receipt


def _hold_them(bill, receipt):
    """If that payment is what cleared an inpatient to leave, they are not clear any more."""
    admission = bill.admission
    if bill.kind != BillKind.IPD or bill.due <= 0 or not admission.is_in_house:
        return
    if receipt.number in admission.bill_note:
        admission.bill_cleared_at = admission.bill_cleared_by = None
        admission.bill_note = ""
        admission.save(update_fields=["bill_cleared_at", "bill_cleared_by", "bill_note", "updated_at"])


# ---------------------------------------------------------------------- refunds


def refundable(*, bill=None, deposit=None):
    """How much could still go back, less what has been promised and not yet paid."""
    if deposit is not None:
        return deposit.left
    promised = bill.refunds.filter(status__in=[RefundStatus.ASKED, RefundStatus.APPROVED])
    return money(bill.overpaid - money(promised.aggregate(n=Sum("amount"))["n"]))


@transaction.atomic
def ask_refund(*, bill=None, deposit=None, amount, reason, actor=None):
    if not (reason or "").strip():
        raise BillingError(_("Say why it is going back."))
    source = bill or deposit
    with tenant_context(source.tenant):
        if bill is not None:
            bill = ledger.refresh(ledger.lock_bill(bill))
        else:
            deposit = Receipt.objects.select_for_update(of=("self",)).get(pk=deposit.pk)
        amount, most = money(amount), refundable(bill=bill, deposit=deposit)
        if amount <= 0 or amount > most:
            raise BillingError(_("No more than %(most)s can go back.") % {"most": max(most, money(0))})
        refund = Refund.objects.create(
            tenant=source.tenant,
            number=DocumentSeries.take("refund", tenant=source.tenant, branch=source.branch),
            patient=source.patient,
            branch=source.branch,
            bill=bill,
            deposit=deposit,
            amount=amount,
            reason=reason.strip()[:200],
            asked_by=actor,
        )
        announce("refund_asked", refund)
        return refund


@transaction.atomic
def decide_refund(refund, *, approve, note="", actor):
    with tenant_context(refund.tenant):
        refund = Refund.objects.select_for_update(of=("self",)).get(pk=refund.pk)
        if refund.status != RefundStatus.ASKED:
            raise BillingError(_("That has already been decided."))
        if refund.asked_by_id == actor.pk:
            raise BillingError(_("You asked for this, so somebody else has to approve it."))
        if not approve and not (note or "").strip():
            raise BillingError(_("Say why it is refused."))
        refund.status = RefundStatus.APPROVED if approve else RefundStatus.REFUSED
        refund.decided_at, refund.decided_by = timezone.now(), actor
        refund.decision_note = (note or "").strip()[:200]
        refund.save()
        return refund


@transaction.atomic
def pay_refund(refund, *, mode, reference="", paid_to="", actor=None):
    """Hand the money over. It comes out of the drawer of whoever pays it."""
    with tenant_context(refund.tenant):
        refund = Refund.objects.select_for_update(of=("self",)).get(pk=refund.pk)
        if refund.status != RefundStatus.APPROVED:
            raise BillingError(_("That refund has not been approved, or was paid already."))
        shift = _need_shift(actor)
        _check_parts([{"mode": mode, "amount": refund.amount, "reference": reference}])
        if mode.kind == PaymentKind.CASH and refund.amount > shift_figures(shift)["expected"]:
            raise BillingError(_("Your drawer does not hold that much cash."))
        refund.status, refund.shift = RefundStatus.PAID, shift
        refund.mode, refund.reference = mode, (reference or "").strip()[:60]
        refund.paid_to = (paid_to or "").strip()[:120] or refund.patient.full_name
        refund.paid_at, refund.paid_by = timezone.now(), actor
        refund.save()
        if refund.bill_id:
            ledger.refresh(ledger.lock_bill(refund.bill))
        return refund
