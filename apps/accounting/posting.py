"""Every document that moves money or stock writes its own balanced journal entry.

Rebuilt from MediPOS. A document has at most one entry (its type and id), and posting again
replaces it, so an entry always says what the document says now: a bill that a payment, a
credit note or an insurer's share changes is posted again as it stands, and `rebuild()` can
make the books afresh from the documents at any time.

Stock is posted a day at a time: everything of one kind that moved on a day, at the cost of
its batch, is one entry. A busy pharmacy's journal would otherwise be its stock ledger again.
"""

import logging
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries

from .chart import cash_mode, money_account, system_account
from .models import EntryKind, JournalEntry, JournalLine, MoveKind

log = logging.getLogger(__name__)
ZERO, CENT = Decimal(0), Decimal("0.01")


class JournalError(Exception):
    """An entry that does not balance, or one made by hand that cannot be kept."""


def _cents(value):
    return Decimal(value or 0).quantize(CENT, ROUND_HALF_UP)


def _day(value):
    if isinstance(value, datetime):
        return timezone.localtime(value).date()
    return value if isinstance(value, date) else timezone.localdate()


@transaction.atomic
def post(source, *, day, lines, memo="", branch=None, user=None):
    """Keep one balanced entry for `source` = (type, id, label), in place of its earlier one.

    `lines` = [(account, debit, credit)]. A negative figure is the other side; lines on one
    account are put together, and what comes to nothing is left out.
    """
    source_type, source_id, label = source
    JournalEntry.objects.filter(source_type=source_type, source_id=source_id).delete()
    merged = {}
    for account, debit, credit in lines:
        held = merged.get(account.pk, (account, ZERO))[1]
        merged[account.pk] = (account, held + _cents(debit) - _cents(credit))
    # Debits first, as an entry is read.
    rows = sorted(((account, net) for account, net in merged.values() if net), key=lambda row: row[1] < 0)
    if not rows:
        return None
    off = sum(net for _account, net in rows)
    if off:
        raise JournalError(_("%(source)s does not balance by %(off)s.") % {"source": label, "off": off})
    entry = JournalEntry.objects.create(
        number=DocumentSeries.take("journal", tenant=_tenant(), branch=branch),
        branch=branch,
        date=_day(day),
        memo=str(memo)[:250],
        source_type=source_type,
        source_id=source_id,
        source_label=str(label)[:40],
        made_by=user,
    )
    JournalLine.objects.bulk_create(
        [
            JournalLine(
                tenant_id=entry.tenant_id,
                entry=entry,
                account=account,
                debit=max(net, ZERO),
                credit=max(-net, ZERO),
            )
            for account, net in rows
        ]
    )
    return entry


def unpost(source_type, source_id):
    JournalEntry.objects.filter(source_type=source_type, source_id=source_id).delete()


def _tenant():
    from apps.core.tenancy import get_current_tenant

    return get_current_tenant()


def _money(mode):
    return money_account(mode or cash_mode())


# ------------------------------------------------------------------------ billing


def post_bill(bill):
    """Issued: owed by the patient, and by their insurer for its share, against what was done."""
    from apps.billing.models import BillStatus, LineKind

    if bill.status != BillStatus.ISSUED:
        return unpost("bill", bill.pk)
    medicines = ZERO
    for line in bill.lines.standing().filter(kind=LineKind.PHARMACY):
        medicines += line.amount - line.tax
    net = bill.total - bill.tax
    return post(
        ("bill", bill.pk, bill.number),
        day=bill.issued_at,
        branch=bill.branch,
        user=bill.issued_by,
        memo=_("Bill %(number)s, %(patient)s") % {"number": bill.number, "patient": bill.patient},
        lines=[
            (system_account("patients_owe"), bill.total - bill.payer_share, 0),
            (system_account("insurers_owe"), bill.payer_share, 0),
            (system_account("medicines"), 0, medicines),
            (system_account("services"), 0, net - medicines),
            (system_account("tax"), 0, bill.tax),
        ],
    )


def post_receipt(receipt):
    """Money in: towards a bill, or held as a deposit until a bill uses it."""
    from apps.billing.models import ReceiptKind

    if receipt.voided_at is not None:
        return unpost("receipt", receipt.pk)
    held = receipt.kind == ReceiptKind.DEPOSIT or receipt.bill_id is None
    lines = [(_money(part.mode), part.amount, 0) for part in receipt.parts.select_related("mode")]
    lines.append(
        (system_account("deposits" if held else "patients_owe"), 0, sum((line[1] for line in lines), ZERO))
    )
    return post(
        ("receipt", receipt.pk, receipt.number),
        day=receipt.taken_at,
        branch=receipt.branch,
        user=receipt.taken_by,
        memo=_("Received from %(patient)s") % {"patient": receipt.patient},
        lines=lines,
    )


def post_deposit_use(use):
    if use.undone_at is not None:
        return unpost("deposit_use", use.pk)
    return post(
        ("deposit_use", use.pk, use.deposit.number),
        day=use.used_at,
        branch=use.bill.branch,
        user=use.used_by,
        memo=_("Deposit %(deposit)s used on %(bill)s")
        % {"deposit": use.deposit.number, "bill": use.bill.number},
        lines=[(system_account("deposits"), use.amount, 0), (system_account("patients_owe"), 0, use.amount)],
    )


def post_refund(refund):
    from apps.billing.models import RefundStatus

    if refund.status != RefundStatus.PAID:
        return unpost("refund", refund.pk)
    side = "patients_owe" if refund.bill_id else "deposits"
    return post(
        ("refund", refund.pk, refund.number),
        day=refund.paid_at,
        branch=refund.branch,
        user=refund.paid_by,
        memo=_("Refund to %(patient)s") % {"patient": refund.patient},
        lines=[(system_account(side), refund.amount, 0), (_money(refund.mode), 0, refund.amount)],
    )


def post_credit_note(note):
    return post(
        ("credit_note", note.pk, note.number),
        day=note.written_at,
        branch=note.bill.branch,
        user=note.written_by,
        memo=_("Taken off %(bill)s: %(reason)s") % {"bill": note.bill.number, "reason": note.reason},
        lines=[
            (system_account("credit_notes"), note.amount, 0),
            (system_account("patients_owe"), 0, note.amount),
        ],
    )


def post_write_off(row):
    side = "insurers_owe" if row.claim_id else "patients_owe"
    return post(
        ("bill_write_off", row.pk, row.bill.number),
        day=row.written_at,
        branch=row.bill.branch,
        user=row.written_by,
        memo=_("Written off on %(bill)s: %(reason)s") % {"bill": row.bill.number, "reason": row.reason},
        lines=[(system_account("bad_debts"), row.amount, 0), (system_account(side), 0, row.amount)],
    )


def post_settlement(settlement):
    return post(
        ("settlement", settlement.pk, settlement.number),
        day=settlement.received_on,
        user=settlement.entered_by,
        memo=_("Paid by %(payer)s") % {"payer": settlement.payer},
        lines=[
            (_money(settlement.mode), settlement.amount, 0),
            (system_account("insurers_owe"), 0, settlement.amount),
        ],
    )


def post_commission(payout):
    return post(
        ("commission", payout.pk, payout.number),
        day=payout.paid_on,
        user=payout.paid_by,
        memo=_("Commission paid to %(doctor)s") % {"doctor": payout.doctor},
        lines=[(system_account("commission"), payout.amount, 0), (_money(payout.mode), 0, payout.amount)],
    )


# ----------------------------------------------------------------------- the shop


def _counter_sale(sale):
    """Sold over the counter and paid for there. A sale that goes on a patient's bill is the
    bill's to post; only its stock leaving is the pharmacy's."""
    return sale.admission_id is None and not sale.on_account


def post_sale(sale):
    if not _counter_sale(sale):
        return unpost("pharmacy_sale", sale.pk)
    # The parts are saved after the sale, one by one: until the last is in, what they do not
    # yet cover is put on the way the sale names, and the entry is posted again with each.
    paid = sale.total - sale.due - sale.points_paid
    lines = [(_money(part.mode), part.amount, 0) for part in sale.payments.select_related("mode")]
    rest = paid - sum((line[1] for line in lines), ZERO)
    if rest:
        lines.append((_money(sale.mode), rest, 0))
    lines += [
        (system_account("customers_owe"), sale.due, 0),
        (system_account("points"), sale.points_paid, 0),
        (system_account("medicines"), 0, sale.total - sale.vat),
        (system_account("tax"), 0, sale.vat),
    ]
    return post(
        ("pharmacy_sale", sale.pk, sale.number),
        day=sale.sold_at,
        branch=sale.store.branch,
        user=sale.sold_by,
        memo=_("Sale %(number)s") % {"number": sale.number},
        lines=lines,
    )


def post_sale_return(back):
    sale = back.sale
    value = back.refund + back.to_account + back.points_value
    if not _counter_sale(sale) or not value:
        return unpost("pharmacy_return", back.pk)
    vat = _cents(value * sale.vat / sale.total) if sale.total else ZERO
    lines = [
        (system_account("tax"), vat, 0),
        (system_account("shop_returns"), value - vat, 0),
        (system_account("customers_owe"), 0, back.to_account),
        (system_account("points"), 0, back.points_value),
    ]
    if back.refund:
        lines.append((_money(back.mode), 0, back.refund))
    return post(
        ("pharmacy_return", back.pk, back.number),
        day=back.returned_at,
        branch=sale.store.branch,
        user=back.returned_by,
        memo=_("Brought back on %(sale)s") % {"sale": sale.number},
        lines=lines,
    )


def post_customer_payment(payment):
    return post(
        ("pharmacy_due", payment.pk, payment.number),
        day=payment.received_at,
        branch=payment.store.branch,
        user=payment.received_by,
        memo=_("Dues paid by %(name)s") % {"name": payment.customer.name},
        lines=[
            (_money(payment.mode), payment.amount, 0),
            (system_account("customers_owe"), 0, payment.amount),
        ],
    )


def post_customer_opening(customer):
    if not customer.opening_due:
        return unpost("customer_opening", customer.pk)
    return post(
        ("customer_opening", customer.pk, customer.name),
        day=customer.created_at,
        memo=_("What %(name)s owed when they started") % {"name": customer.name},
        lines=[
            (system_account("customers_owe"), customer.opening_due, 0),
            (system_account("opening"), 0, customer.opening_due),
        ],
    )


# ----------------------------------------------------------------- buying medicines


def post_supplier_invoice(invoice):
    """The supplier's bill: what was delivered becomes owed. A bill brought across from another
    system stands for deliveries before these books began."""
    from apps.pharmacy.medipos import OPENING_BILL

    side = "opening" if invoice.invoice_no == OPENING_BILL else "not_billed"
    return post(
        ("supplier_invoice", invoice.pk, invoice.invoice_no),
        day=invoice.invoice_date,
        user=invoice.entered_by,
        memo=_("Bill %(number)s from %(supplier)s")
        % {"number": invoice.invoice_no, "supplier": invoice.supplier},
        lines=[
            (system_account(side), invoice.amount, 0),
            (system_account("suppliers_owed"), 0, invoice.amount),
        ],
    )


def post_supplier_payment(payment):
    return post(
        ("supplier_payment", payment.pk, payment.invoice.invoice_no),
        day=payment.paid_on,
        user=payment.paid_by,
        memo=_("Paid to %(supplier)s") % {"supplier": payment.invoice.supplier},
        lines=[
            (system_account("suppliers_owed"), payment.amount, 0),
            (_money(payment.mode), 0, payment.amount),
        ],
    )


def post_supplier_return(back):
    """Stock out at its cost; the supplier's credit off what we owe; any gap is a loss."""
    cost = _cents(back.batch.unit_cost * back.quantity)
    side = "suppliers_owed" if back.invoice_id else "not_billed"
    return post(
        ("supplier_return", back.pk, back.number),
        day=back.returned_at,
        branch=back.store.branch,
        user=back.returned_by,
        memo=_("Sent back to %(supplier)s") % {"supplier": back.supplier},
        lines=[
            (system_account(side), back.credit, 0),
            (system_account("stock_loss"), cost - back.credit, 0),
            (system_account("medicine_stock"), 0, cost),
        ],
    )


# -------------------------------------------------------------------------- stock

#: What the other side of medicines coming in or going out is, by the kind of move.
#: Moves between stores change nothing, and a return to the supplier is its own document.
MEDICINE_SIDE = {
    "opening": "opening",
    "receipt": "not_billed",
    "sale": "cogs",
    "sale_return": "cogs",
    "theatre": "cogs",
    "theatre_back": "cogs",
    "expired": "stock_loss",
    "damaged": "stock_loss",
    "count": "stock_loss",
}
SUPPLY_SIDE = {
    "opening": "opening",
    "received": "stores_owed",
    "issued": "supplies_used",
    "returned": "supplies_used",
    "damaged": "stock_loss",
    "expired": "stock_loss",
    "lost": "stock_loss",
    "counted": "stock_loss",
    "to_supplier": "stores_owed",
}


def _bounds(day):
    start = timezone.make_aware(datetime.combine(day, datetime.min.time()))
    return start, start + timedelta(days=1)


def post_medicine_day(kind, day):
    from apps.pharmacy.models import MoveKind as Kind
    from apps.pharmacy.models import StockMove

    source = f"medicine_stock:{kind}"
    if kind not in MEDICINE_SIDE:
        return None
    start, end = _bounds(day)
    moves = StockMove.objects.filter(kind=kind, moved_at__gte=start, moved_at__lt=end)
    value = _cents(moves.aggregate(n=Sum(F("quantity") * F("batch__unit_cost")))["n"])
    return post(
        (source, day.toordinal(), date_format(day, "j M Y")),
        day=day,
        memo=_("Medicines: %(what)s") % {"what": Kind(kind).label},
        lines=[(system_account("medicine_stock"), value, 0), (system_account(MEDICINE_SIDE[kind]), 0, value)],
    )


def post_supply_day(kind, day):
    from apps.inventory.models import ItemMove, ItemMoveKind

    source = f"supply_stock:{kind}"
    if kind not in SUPPLY_SIDE:
        return None
    start, end = _bounds(day)
    moves = ItemMove.objects.filter(kind=kind, moved_at__gte=start, moved_at__lt=end)
    value = _cents(moves.aggregate(n=Sum(F("quantity") * F("unit_cost")))["n"])
    return post(
        (source, day.toordinal(), date_format(day, "j M Y")),
        day=day,
        memo=_("Storeroom: %(what)s") % {"what": ItemMoveKind(kind).label},
        lines=[(system_account("supplies_stock"), value, 0), (system_account(SUPPLY_SIDE[kind]), 0, value)],
    )


# -------------------------------------------------------------------------- staff


def post_payslip(slip):
    """Paid: the whole salary is the expense; a loan instalment taken off comes back to us,
    what else was held back is owed on (tax, the provident fund), and the rest was paid."""
    if slip.paid_on is None:
        return unpost("payslip", slip.pk)
    loans = _cents(slip.repayments.aggregate(n=Sum("amount"))["n"])
    return post(
        ("payslip", slip.pk, slip.number),
        day=slip.paid_on,
        branch=slip.run.branch,
        user=slip.paid_by,
        memo=_("Salary of %(name)s for %(month)s")
        % {"name": slip.employee.full_name, "month": date_format(slip.run.month, "F Y")},
        lines=[
            (system_account("salaries"), slip.earned, 0),
            (system_account("staff_loans"), 0, loans),
            (system_account("deductions"), 0, slip.taken_off - loans),
            (_money(slip.mode), 0, slip.net),
        ],
    )


def post_loan(loan):
    if loan.given_on is None:
        return unpost("staff_loan", loan.pk)
    return post(
        ("staff_loan", loan.pk, loan.number),
        day=loan.given_on,
        user=loan.given_by,
        memo=_("Lent to %(name)s") % {"name": loan.employee.full_name},
        lines=[(system_account("staff_loans"), loan.amount, 0), (_money(loan.mode), 0, loan.amount)],
    )


def post_loan_repayment(row):
    """Paid back by hand. An instalment taken off a salary is the payslip's."""
    if row.payslip_id:
        return unpost("loan_repayment", row.pk)
    return post(
        ("loan_repayment", row.pk, row.loan.number),
        day=row.paid_on,
        user=row.added_by,
        memo=_("Paid back by %(name)s") % {"name": row.loan.employee.full_name},
        lines=[(_money(None), row.amount, 0), (system_account("staff_loans"), 0, row.amount)],
    )


# ------------------------------------------------------------------ made by hand


def post_money_entry(entry):
    money = _money(entry.mode)
    if entry.kind == EntryKind.INCOME:
        lines = [(money, entry.amount, 0), (entry.account, 0, entry.amount)]
    else:
        lines = [(entry.account, entry.amount, 0), (money, 0, entry.amount)]
    return post(
        (entry.kind, entry.pk, entry.number),
        day=entry.date,
        branch=entry.branch,
        user=entry.made_by,
        memo=entry.note or entry.account.label,
        lines=lines,
    )


def post_fund_move(move):
    amount = move.amount
    if move.kind == MoveKind.TRANSFER:
        lines = [(_money(move.to_mode), amount, 0), (_money(move.from_mode), 0, amount)]
    elif move.kind == MoveKind.DEPOSIT:
        lines = [(_money(move.to_mode), amount, 0), (system_account("capital"), 0, amount)]
    else:
        lines = [(system_account("drawings"), amount, 0), (_money(move.from_mode), 0, amount)]
    return post(
        ("fund_move", move.pk, move.number),
        day=move.date,
        branch=move.branch,
        user=move.made_by,
        memo=move.note or move.get_kind_display(),
        lines=lines,
    )


@transaction.atomic
def post_by_hand(*, day, memo, lines, branch=None, user=None):
    """A journal entry somebody writes: [(account, debit, credit)], which has to balance."""
    lines = [(account, _cents(debit), _cents(credit)) for account, debit, credit in lines if debit or credit]
    if len(lines) < 2:
        raise JournalError(_("An entry needs at least two lines."))
    for _account, debit, credit in lines:
        if debit < 0 or credit < 0 or (debit and credit):
            raise JournalError(_("Each line is a debit or a credit, and more than nought."))
    debits, credits = sum(row[1] for row in lines), sum(row[2] for row in lines)
    if debits != credits:
        raise JournalError(
            _("Debits come to %(debits)s and credits to %(credits)s. They have to be the same.")
            % {"debits": debits, "credits": credits}
        )
    entry = JournalEntry.objects.create(
        number=DocumentSeries.take("journal", tenant=_tenant(), branch=branch),
        branch=branch,
        date=day,
        memo=memo[:250],
        made_by=user,
    )
    JournalLine.objects.bulk_create(
        [
            JournalLine(tenant_id=entry.tenant_id, entry=entry, account=account, debit=debit, credit=credit)
            for account, debit, credit in lines
        ]
    )
    return entry


# -------------------------------------------------------- the documents, all together


def documents():
    """[(model, source type, post, everything there is to post)] for the signals and `rebuild`."""
    from apps.billing import models as billing
    from apps.hrm import models as hrm
    from apps.pharmacy import models as pharmacy

    from .models import FundMove, MoneyEntry

    return [
        (billing.Bill, "bill", post_bill, billing.Bill.objects.filter(status="issued")),
        (billing.Receipt, "receipt", post_receipt, billing.Receipt.objects.standing()),
        (
            billing.DepositUse,
            "deposit_use",
            post_deposit_use,
            billing.DepositUse.objects.filter(undone_at=None),
        ),
        (billing.Refund, "refund", post_refund, billing.Refund.objects.filter(status="paid")),
        (billing.CreditNote, "credit_note", post_credit_note, billing.CreditNote.objects.all()),
        (billing.WriteOff, "bill_write_off", post_write_off, billing.WriteOff.objects.all()),
        (billing.Settlement, "settlement", post_settlement, billing.Settlement.objects.all()),
        (billing.CommissionPayout, "commission", post_commission, billing.CommissionPayout.objects.all()),
        (pharmacy.Sale, "pharmacy_sale", post_sale, pharmacy.Sale.objects.all()),
        (pharmacy.SaleReturn, "pharmacy_return", post_sale_return, pharmacy.SaleReturn.objects.all()),
        (
            pharmacy.CustomerPayment,
            "pharmacy_due",
            post_customer_payment,
            pharmacy.CustomerPayment.objects.all(),
        ),
        (
            pharmacy.Customer,
            "customer_opening",
            post_customer_opening,
            pharmacy.Customer.objects.exclude(opening_due=0),
        ),
        (
            pharmacy.SupplierInvoice,
            "supplier_invoice",
            post_supplier_invoice,
            pharmacy.SupplierInvoice.objects.all(),
        ),
        (
            pharmacy.SupplierPayment,
            "supplier_payment",
            post_supplier_payment,
            pharmacy.SupplierPayment.objects.all(),
        ),
        (
            pharmacy.SupplierReturn,
            "supplier_return",
            post_supplier_return,
            pharmacy.SupplierReturn.objects.all(),
        ),
        (hrm.Payslip, "payslip", post_payslip, hrm.Payslip.objects.filter(paid_on__isnull=False)),
        (hrm.Loan, "staff_loan", post_loan, hrm.Loan.objects.filter(given_on__isnull=False)),
        (
            hrm.LoanRepayment,
            "loan_repayment",
            post_loan_repayment,
            hrm.LoanRepayment.objects.filter(payslip=None),
        ),
        (MoneyEntry, None, post_money_entry, MoneyEntry.objects.all()),
        (FundMove, "fund_move", post_fund_move, FundMove.objects.all()),
    ]


def is_on(tenant):
    """Books are kept for a business whose plan has them, or that has no plan."""
    return tenant is not None and tenant.includes("accounting")


def safely(tenant, work, *args):
    """Post without stopping the hospital's own work. A failure is logged, and `rebuild_books`
    puts it right; under test it is raised, so a rule that does not balance is seen."""
    if not is_on(tenant):
        return None
    with tenant_context(tenant):
        try:
            with transaction.atomic():
                return work(*args)
        except Exception:
            if getattr(settings, "BOOKS_STRICT", False):
                raise
            log.exception("Could not post %s %s to the books", getattr(work, "__name__", work), args)
            return None


@transaction.atomic
def rebuild(tenant):
    """Make the books afresh from the documents. Entries written by hand are kept."""
    from apps.inventory.models import ItemMove
    from apps.pharmacy.models import StockMove

    from .chart import ensure_chart

    count = 0
    with tenant_context(tenant):
        ensure_chart()
        JournalEntry.objects.exclude(source_type="").delete()
        for _model, _kind, work, rows in documents():
            for row in rows.iterator():
                count += bool(work(row))
        for model, work in ((StockMove, post_medicine_day), (ItemMove, post_supply_day)):
            done = set()
            for kind, moved_at in model.objects.values_list("kind", "moved_at").iterator():
                key = (kind, timezone.localtime(moved_at).date())
                if key not in done:
                    done.add(key)
                    count += bool(work(*key))
    return count
