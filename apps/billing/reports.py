"""The day's takings, who still owes what, and a patient's whole account."""

from collections import defaultdict
from decimal import Decimal

from django.db.models import Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.masters.models import PaymentKind
from apps.pharmacy.models import Sale, SaleReturn

from .models import (
    Bill,
    CashShift,
    Claim,
    CommissionPayout,
    CreditNote,
    Receipt,
    ReceiptPart,
    Refund,
    RefundStatus,
    Settlement,
    money,
)

#: How long a debt has been owed, in days: the last column is everything older.
AGES = ((30, _("Up to 30 days")), (60, _("31 to 60")), (90, _("61 to 90")), (None, _("Over 90")))


def _within(start, end, field):
    return {f"{field}__date__gte": start, f"{field}__date__lte": end}


def _moves(start, end, branch=None):
    """Every way money came in or went out: payments, counter sales, refunds, returns."""

    def within(field):
        return _within(start, end, field)

    here = {"branch": branch} if branch else {}
    parts = ReceiptPart.objects.filter(
        receipt__voided_at__isnull=True,
        **within("receipt__taken_at"),
        **({"receipt__branch": branch} if branch else {}),
    )
    refunds = Refund.objects.filter(status=RefundStatus.PAID, **within("paid_at"), **here)
    at_pharmacy = {"store__branch": branch} if branch else {}
    sales = Sale.objects.filter(
        admission__isnull=True, total__gt=0, **within("sold_at"), **at_pharmacy
    ).exclude(mode__kind=PaymentKind.CREDIT)
    returned_at = {"sale__store__branch": branch} if branch else {}
    returns = SaleReturn.objects.filter(
        mode__isnull=False, refund__gt=0, **within("returned_at"), **returned_at
    ).exclude(mode__kind=PaymentKind.CREDIT)

    return parts, sales, refunds, returns


def takings_by_day(start, end, branch=None):
    """{day: net}, adding up to the same figure `collections` gives for those days."""
    parts, sales, refunds, returns = _moves(start, end, branch)
    found = defaultdict(Decimal)
    for rows, when, amount, sign in (
        (parts, "receipt__taken_at", "amount", 1),
        (sales, "sold_at", "total", 1),
        (refunds, "paid_at", "amount", -1),
        (returns, "returned_at", "refund", -1),
    ):
        for row in rows.order_by().values(day=TruncDate(when)).annotate(n=Sum(amount)):
            found[row["day"]] += sign * money(row["n"])
    return found


def collections(start, end, branch=None):
    """Money in and out between two dates, by how it was paid."""
    here = {"branch": branch} if branch else {}

    def within(field):
        return _within(start, end, field)

    parts, sales, refunds, returns = _moves(start, end, branch)
    modes = defaultdict(lambda: defaultdict(Decimal))

    def add(queryset, column, field="amount"):
        for row in queryset.order_by().values("mode__name").annotate(n=Sum(field)):
            modes[row["mode__name"] or "--"][column] += money(row["n"])

    add(parts.filter(receipt__kind="payment"), "bills")
    add(parts.filter(receipt__kind="deposit"), "deposits")
    add(sales, "pharmacy", "total")
    add(refunds, "refunds")
    add(returns, "refunds", "refund")
    columns = ("bills", "deposits", "pharmacy", "refunds")
    rows = []
    for mode, figures in sorted(modes.items()):
        row = {"mode": mode, **{name: money(figures[name]) for name in columns}}
        row["net"] = money(row["bills"] + row["deposits"] + row["pharmacy"] - row["refunds"])
        rows.append(row)
    total = {name: money(sum(row[name] for row in rows)) for name in (*columns, "net")}

    billed = Bill.objects.issued().filter(**within("issued_at"), **here)
    settlements = Settlement.objects.filter(received_on__range=(start, end)).select_related("payer", "mode")
    return {
        "rows": rows,
        "total": total,
        "people": _by_person(parts, refunds),
        "billed": money(billed.aggregate(n=Sum("total"))["n"]),
        "discount": money(billed.aggregate(n=Sum("discount"))["n"]),
        "bill_count": billed.count(),
        "credited": money(
            CreditNote.objects.filter(
                **within("written_at"), **({"bill__branch": branch} if branch else {})
            ).aggregate(n=Sum("amount"))["n"]
        ),
        # Straight into the bank, and not at any one branch, so not in the table above.
        "settlements": list(settlements),
        "settled": money(settlements.aggregate(n=Sum("amount"))["n"]),
        "commission": money(
            CommissionPayout.objects.filter(paid_on__range=(start, end)).aggregate(n=Sum("amount"))["n"]
        ),
        "shifts": list(
            CashShift.objects.filter(**within("opened_at"), **here)
            .select_related("user")
            .order_by("opened_at")
        ),
    }


def _by_person(parts, refunds):
    found = defaultdict(lambda: {"taken": Decimal(0), "refunded": Decimal(0)})
    names = ("receipt__taken_by__full_name", "receipt__shift")
    for row in parts.order_by().values(*names).annotate(n=Sum("amount")):
        name = row["receipt__taken_by__full_name"] or ("--" if row["receipt__shift"] else str(_("Online")))
        found[name]["taken"] += money(row["n"])
    for row in refunds.order_by().values("paid_by__full_name").annotate(n=Sum("amount")):
        found[row["paid_by__full_name"] or "--"]["refunded"] += money(row["n"])
    return [
        {"name": name, **row, "net": money(row["taken"] - row["refunded"])}
        for name, row in sorted(found.items())
    ]


def _age(day):
    days = (timezone.localdate() - day).days
    return next(index for index, (limit, _label) in enumerate(AGES) if limit is None or days <= limit)


def dues(branch=None):
    """Every patient's debt, oldest first, with the last thing anybody said about it."""
    rows = Bill.objects.owing().select_related("patient", "admission").prefetch_related("due_notes")
    if branch is not None:
        rows = rows.filter(branch=branch)
    rows, ages = list(rows.order_by("issued_at")), [Decimal(0)] * len(AGES)
    for bill in rows:
        bill.age = _age(timezone.localtime(bill.issued_at).date())
        bill.days = (timezone.localdate() - timezone.localtime(bill.issued_at).date()).days
        bill.last_note = next(iter(bill.due_notes.all()), None)
        promised = bill.last_note.promised_on if bill.last_note else None
        bill.broke_promise = bool(promised and promised < timezone.localdate())
        ages[bill.age] += bill.due
    return rows, _ageing(ages)


def _ageing(ages):
    return [{"label": label, "amount": money(ages[n])} for n, (_limit, label) in enumerate(AGES)]


def owed_by_payers():
    """What each insurer owes, and for how long."""
    found = {}
    for claim in Claim.objects.unpaid().select_related("payer"):
        if claim.balance <= 0:
            continue
        row = found.setdefault(
            claim.payer, {"payer": claim.payer, "claims": 0, "late": 0, "ages": [Decimal(0)] * len(AGES)}
        )
        row["claims"] += 1
        row["late"] += claim.is_late
        row["ages"][_age(claim.submitted_on)] += claim.balance
    table = sorted(found.values(), key=lambda row: -sum(row["ages"]))
    for row in table:
        row["total"] = money(sum(row["ages"]))
        row["ages"] = _ageing(row["ages"])
    return table


def statement(patient):
    """Everything that happened to one patient's account, with the balance after each."""
    rows = []

    def add(when, what, reference, charge=0, paid=0, url=""):
        rows.append(
            {"when": when, "what": what, "reference": reference, "charge": charge, "paid": paid, "url": url}
        )

    bills = patient.bills.issued().prefetch_related("credit_notes", "write_offs", "claims__payer")
    for bill in bills:
        add(bill.issued_at, _("Bill"), bill.number, charge=bill.total, url=bill.get_absolute_url())
        for note in bill.credit_notes.all():
            add(note.written_at, _("Credit note"), note.number, paid=note.amount)
        for off in bill.write_offs.all():
            if off.claim_id is None:
                add(off.written_at, _("Written off"), bill.number, paid=off.amount)
        for claim in bill.claims.all():
            if claim.share:
                add(
                    bill.issued_at,
                    _("Paid by %(payer)s") % {"payer": claim.payer},
                    claim.number,
                    paid=claim.share,
                )
    for receipt in Receipt.objects.standing().filter(patient=patient):
        add(receipt.taken_at, receipt.get_kind_display(), receipt.number, paid=receipt.amount)
    for refund in patient.refunds.filter(status=RefundStatus.PAID):
        add(refund.paid_at, _("Refund"), refund.number, charge=refund.amount)
    rows.sort(key=lambda row: row["when"])
    balance = Decimal(0)
    for row in rows:
        balance += money(row["charge"]) - money(row["paid"])
        row["balance"] = money(balance)
    return rows, money(balance)
