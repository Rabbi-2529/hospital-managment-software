"""Ordering, counting in, and paying for it.

An order promises nothing to the stock ledger. A delivery does: receiving goods makes
the batches and puts them on the shelf in one transaction, and it is never edited after.
A mistake is corrected by a count or a return, both of which leave a line saying so.
"""

from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries

from .models import (
    Batch,
    GoodsReceipt,
    GoodsReceiptLine,
    MoveKind,
    OrderStatus,
    PurchaseOrder,
    PurchaseOrderLine,
    SupplierInvoice,
    SupplierPayment,
    SupplierReturn,
    money,
)
from .stock import PharmacyError, move


def _lock(model, obj):
    return model.objects.select_for_update(of=("self",)).get(pk=obj.pk)


# ---------------------------------------------------------------------- orders


@transaction.atomic
def save_order(*, supplier, store, lines, order=None, expected_on=None, note="", actor=None):
    """`lines` is [{medicine, packs, pack_size, pack_cost}]. Only a draft can change."""
    if not lines:
        raise PharmacyError(_("Add at least one medicine."))
    seen = [line["medicine"].pk for line in lines]
    if len(seen) != len(set(seen)):
        raise PharmacyError(_("The same medicine is on the order twice."))
    tenant = store.tenant
    with tenant_context(tenant):
        if order is None:
            order = PurchaseOrder(
                tenant=tenant,
                number=DocumentSeries.take("purchase_order", tenant=tenant, branch=store.branch),
                raised_by=actor,
            )
        else:
            order = _lock(PurchaseOrder, order)
            if order.status != OrderStatus.DRAFT:
                raise PharmacyError(_("This order has gone to the supplier and cannot change."))
            order.lines.all().delete()
        order.supplier, order.store = supplier, store
        order.expected_on, order.note = expected_on, (note or "").strip()[:250]
        order.save()
        for line in lines:
            row = PurchaseOrderLine(tenant=tenant, order=order, **line)
            row.full_clean(exclude=["tenant"])
            row.save()
        return order


@transaction.atomic
def send_order(order, *, actor=None):
    with tenant_context(order.tenant):
        order = _lock(PurchaseOrder, order)
        if order.status != OrderStatus.DRAFT:
            raise PharmacyError(_("That order has already been sent."))
        order.status = OrderStatus.SENT
        order.ordered_on = timezone.localdate()
        order.save(update_fields=["status", "ordered_on", "updated_at"])
        return order


@transaction.atomic
def close_order(order, *, actor=None):
    """Stop waiting: cancel it, or accept that the rest is not coming."""
    with tenant_context(order.tenant):
        order = _lock(PurchaseOrder, order)
        if order.status in (OrderStatus.RECEIVED, OrderStatus.CANCELLED):
            raise PharmacyError(_("That order is already closed."))
        order.status = OrderStatus.RECEIVED if order.receipts.exists() else OrderStatus.CANCELLED
        order.save(update_fields=["status", "updated_at"])
        return order


# ------------------------------------------------------------------ deliveries


@transaction.atomic
def receive_goods(*, lines, supplier=None, store=None, order=None, challan_no="", note="", actor=None):
    """Count a delivery in. Returns (receipt, warnings).

    With an order, the supplier and the store are the order's, whatever was passed.

    `lines` is [{medicine, batch_no, expires_on, packs, free_packs, pack_size, pack_cost,
    sale_price, order_line}]. The cost of one unit counts the free packs, because ten
    boxes for the price of nine really did cost less each.
    """
    lines = [line for line in lines if line.get("packs")]
    if not lines:
        raise PharmacyError(_("Nothing was received."))
    tenant = (order or store).tenant
    warnings = []
    with tenant_context(tenant):
        if order is not None:
            order = _lock(PurchaseOrder, order)
            if not order.is_open:
                raise PharmacyError(_("That order is not waiting for a delivery."))
            supplier, store = order.supplier, order.store
        receipt = GoodsReceipt.objects.create(
            tenant=tenant,
            number=DocumentSeries.take("goods_receipt", tenant=tenant, branch=store.branch),
            supplier=supplier,
            store=store,
            order=order,
            challan_no=(challan_no or "").strip()[:40],
            note=(note or "").strip()[:200],
            received_by=actor,
        )
        for line in lines:
            warnings += _receive_line(receipt, actor=actor, **line)
        if order is not None:
            rows = order.lines.prefetch_related("received")
            done = all(not row.packs_due for row in rows)
            order.status = OrderStatus.RECEIVED if done else OrderStatus.PARTLY
            order.save(update_fields=["status", "updated_at"])
        return receipt, warnings


def _receive_line(
    receipt,
    *,
    medicine,
    batch_no,
    expires_on,
    packs,
    pack_size,
    pack_cost,
    sale_price,
    free_packs=0,
    order_line=None,
    actor=None,
):
    free_packs = free_packs or 0
    if expires_on < timezone.localdate():
        raise PharmacyError(
            _("%(medicine)s, batch %(batch)s, has expired. Send it back.")
            % {"medicine": medicine, "batch": batch_no}
        )
    if order_line is not None:
        if order_line.order_id != receipt.order_id or order_line.medicine_id != medicine.pk:
            raise PharmacyError(_("%(medicine)s is not on that line of the order.") % {"medicine": medicine})
        if packs > order_line.packs_due:
            raise PharmacyError(
                _("%(medicine)s: %(due)d packs were still due, not %(packs)d. Enter extras as free packs.")
                % {"medicine": medicine, "due": order_line.packs_due, "packs": packs}
            )
    units = (packs + free_packs) * pack_size
    unit_cost = (Decimal(pack_cost) * packs / units).quantize(Decimal("0.0001"))
    batch = Batch(
        tenant=receipt.tenant,
        medicine=medicine,
        batch_no=(batch_no or "").strip(),
        expires_on=expires_on,
        unit_cost=unit_cost,
        sale_price=sale_price,
        supplier=receipt.supplier,
    )
    batch.full_clean(exclude=["tenant"])
    batch.save()
    row = GoodsReceiptLine(
        tenant=receipt.tenant,
        receipt=receipt,
        order_line=order_line,
        batch=batch,
        packs=packs,
        free_packs=free_packs,
        pack_size=pack_size,
        pack_cost=pack_cost,
    )
    row.full_clean(exclude=["tenant"])
    row.save()
    move(
        receipt.store,
        batch,
        units,
        kind=MoveKind.RECEIPT,
        reference=receipt.number,
        actor=actor,
    )
    if sale_price < unit_cost:
        return [
            _("%(medicine)s sells at %(price)s and cost %(cost)s each. Check the pack size.")
            % {"medicine": medicine, "price": money(sale_price), "cost": money(unit_cost)}
        ]
    return []


# ------------------------------------------------------------------ the money


@transaction.atomic
def enter_invoice(
    *, supplier, invoice_no, invoice_date, amount, receipts=(), due_on=None, note="", actor=None
):
    """The supplier's bill, tied to the deliveries it is for."""
    with tenant_context(supplier.tenant):
        for receipt in receipts:
            if receipt.supplier_id != supplier.pk:
                raise PharmacyError(_("%(number)s came from another supplier.") % {"number": receipt})
            if receipt.invoice_id:
                raise PharmacyError(_("%(number)s is already on an invoice.") % {"number": receipt})
        invoice = SupplierInvoice(
            tenant=supplier.tenant,
            supplier=supplier,
            invoice_no=(invoice_no or "").strip(),
            invoice_date=invoice_date,
            due_on=due_on or invoice_date + timedelta(days=supplier.credit_days),
            amount=amount,
            note=(note or "").strip()[:200],
            entered_by=actor,
        )
        if SupplierInvoice.objects.filter(supplier=supplier, invoice_no__iexact=invoice.invoice_no).exists():
            raise PharmacyError(_("That invoice number is already entered for this supplier."))
        invoice.full_clean(exclude=["tenant"])
        invoice.save()
        GoodsReceipt.objects.filter(pk__in=[r.pk for r in receipts]).update(invoice=invoice)
        return invoice


@transaction.atomic
def pay_invoice(invoice, *, amount, mode, reference="", paid_on=None, actor=None):
    with tenant_context(invoice.tenant):
        invoice = _lock(SupplierInvoice, invoice)
        if amount > invoice.balance:
            raise PharmacyError(_("Only %(balance)s is still owed.") % {"balance": invoice.balance})
        if mode.needs_reference and not (reference or "").strip():
            raise PharmacyError(_("%(mode)s needs a transaction number.") % {"mode": mode})
        paid_on = paid_on or timezone.localdate()
        if paid_on > timezone.localdate():
            raise PharmacyError(_("That date has not come yet."))
        payment = SupplierPayment(
            tenant=invoice.tenant,
            invoice=invoice,
            amount=amount,
            mode=mode,
            reference=(reference or "").strip()[:60],
            paid_on=paid_on,
            paid_by=actor,
        )
        payment.full_clean(exclude=["tenant"])
        payment.save()
        return payment


@transaction.atomic
def return_to_supplier(store, batch, *, quantity, reason, credit=0, invoice=None, actor=None):
    """Send a batch back, and take the credit off a bill when there is one to take it off."""
    if batch.supplier_id is None:
        raise PharmacyError(_("Nobody knows who supplied that batch."))
    if not (reason or "").strip():
        raise PharmacyError(_("Say why it is going back."))
    if quantity < 1:
        raise PharmacyError(_("Enter how many."))
    credit = money(credit)
    with tenant_context(store.tenant):
        if invoice is not None:
            invoice = _lock(SupplierInvoice, invoice)
            if invoice.supplier_id != batch.supplier_id:
                raise PharmacyError(_("That invoice is from another supplier."))
            if credit > invoice.balance:
                raise PharmacyError(_("Only %(balance)s is still owed.") % {"balance": invoice.balance})
        elif credit:
            raise PharmacyError(_("Choose the invoice the credit comes off."))
        back = SupplierReturn.objects.create(
            tenant=store.tenant,
            number=DocumentSeries.take("supplier_return", tenant=store.tenant, branch=store.branch),
            supplier_id=batch.supplier_id,
            store=store,
            batch=batch,
            quantity=quantity,
            credit=credit,
            invoice=invoice,
            reason=reason.strip()[:200],
            returned_by=actor,
        )
        move(
            store,
            batch,
            -quantity,
            kind=MoveKind.SUPPLIER_RETURN,
            reference=back.number,
            note=reason,
            actor=actor,
        )
        return back
