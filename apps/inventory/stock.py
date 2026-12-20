"""Items in, items out, and what is left. The only file that writes a level or a move."""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries

from .models import (
    CountStatus,
    ItemCategory,
    ItemIssue,
    ItemIssueLine,
    ItemLevel,
    ItemMove,
    ItemMoveKind,
    ItemReceipt,
    ItemReceiptLine,
    Requisition,
    RequisitionLine,
    RequisitionStatus,
    StockCount,
    StockCountLine,
    Storeroom,
    money,
)

#: What somebody may do to the shelf by hand, and which way it moves the stock.
BY_HAND = {
    ItemMoveKind.RETURNED: 1,
    ItemMoveKind.DAMAGED: -1,
    ItemMoveKind.EXPIRED: -1,
    ItemMoveKind.LOST: -1,
    ItemMoveKind.TO_SUPPLIER: -1,
}


class InventoryError(ValidationError):
    """A refusal somebody at the store window can act on."""


def ensure_default_storeroom(tenant, branch):
    """One storeroom and the categories most hospitals start from."""
    with tenant_context(tenant):
        if Storeroom.objects.exists():
            return False
        Storeroom.objects.create(tenant=tenant, branch=branch, name="Central store", code="STORE")
        for name, code in (
            ("Ward consumables", "WARD"),
            ("Linen", "LINEN"),
            ("Cleaning", "CLEAN"),
            ("Stationery", "STAT"),
            ("Kitchen", "KITCH"),
            ("Maintenance parts", "PARTS"),
        ):
            ItemCategory.objects.get_or_create(tenant=tenant, code=code, defaults={"name": name})
        return True


@transaction.atomic
def move(store, item, quantity, *, kind, unit_cost=None, department=None, reference="", note="", actor=None):
    """Change the stock of one item, and write down why.

    Coming in at a price moves the average. Coming in without one (handed back, found in
    a count) comes in at the average already there, and leaves it alone.
    """
    if not quantity:
        raise InventoryError(_("Enter how many."))
    level, _made = ItemLevel.objects.get_or_create(tenant=store.tenant, store=store, item=item)
    level = ItemLevel.objects.select_for_update(of=("self",)).get(pk=level.pk)
    if level.quantity + quantity < 0:
        raise InventoryError(
            _("Only %(left)d of %(item)s in %(store)s.")
            % {"left": level.quantity, "item": item, "store": store}
        )
    cost = level.unit_cost if unit_cost is None else Decimal(unit_cost)
    if quantity > 0 and unit_cost is not None:
        held = level.unit_cost * level.quantity
        level.unit_cost = ((held + cost * quantity) / (level.quantity + quantity)).quantize(Decimal("0.0001"))
    level.quantity += quantity
    level.save(update_fields=["quantity", "unit_cost", "updated_at"])
    return ItemMove.objects.create(
        tenant=store.tenant,
        store=store,
        item=item,
        kind=kind,
        quantity=quantity,
        balance=level.quantity,
        unit_cost=cost,
        department=department,
        reference=reference[:60],
        note=(note or "").strip()[:200],
        moved_by=actor,
    )


def add_opening_stock(store, *, item, units, unit_cost=0, actor=None):
    with tenant_context(store.tenant):
        return move(store, item, units, kind=ItemMoveKind.OPENING, unit_cost=unit_cost or 0, actor=actor)


def correct(store, *, item, kind, units, note, department=None, actor=None):
    """Something was broken, lost, sent back or handed back in."""
    if kind not in BY_HAND:
        raise InventoryError(_("That cannot be entered by hand."))
    if not (note or "").strip():
        raise InventoryError(_("Write what happened."))
    if kind == ItemMoveKind.RETURNED and department is None:
        raise InventoryError(_("Say which department handed it back."))
    with tenant_context(store.tenant):
        return move(
            store, item, BY_HAND[kind] * units, kind=kind, department=department, note=note, actor=actor
        )


@transaction.atomic
def transfer(*, from_store, to_store, item, units, note="", actor=None):
    """Between storerooms, in one step: the same person usually wheels it across."""
    if from_store.pk == to_store.pk:
        raise InventoryError(_("Choose another storeroom."))
    with tenant_context(from_store.tenant):
        common = {"note": note, "actor": actor}
        out = move(from_store, item, -units, kind=ItemMoveKind.SENT, reference=str(to_store), **common)
        move(
            to_store,
            item,
            units,
            kind=ItemMoveKind.ARRIVED,
            unit_cost=out.unit_cost,
            reference=str(from_store),
            **common,
        )
        return out


@transaction.atomic
def receive(store, lines, *, supplier=None, challan_no="", note="", actor=None):
    """Count a delivery in. `lines` is [{item, quantity, amount}]."""
    if not lines:
        raise InventoryError(_("Add at least one item."))
    with tenant_context(store.tenant):
        challan_no = (challan_no or "").strip()
        seen = ItemReceipt.objects.filter(supplier=supplier, challan_no__iexact=challan_no)
        if supplier is not None and challan_no and seen.exists():
            raise InventoryError(_("That delivery note is already entered for this supplier."))
        receipt = ItemReceipt.objects.create(
            tenant=store.tenant,
            number=DocumentSeries.take("item_receipt", tenant=store.tenant, branch=store.branch),
            store=store,
            supplier=supplier,
            challan_no=challan_no[:40],
            note=(note or "").strip()[:200],
            received_by=actor,
        )
        for line in lines:
            ItemReceiptLine.objects.create(tenant=store.tenant, receipt=receipt, **line)
            move(
                store,
                line["item"],
                line["quantity"],
                kind=ItemMoveKind.RECEIVED,
                unit_cost=Decimal(line["amount"]) / line["quantity"],
                reference=receipt.number,
                actor=actor,
            )
        return receipt


# ----------------------------------------------------------------- requisitions


def _lock(requisition):
    return Requisition.objects.select_for_update(of=("self",)).get(pk=requisition.pk)


@transaction.atomic
def ask(*, store, department, lines, needed_by=None, reason="", actor=None):
    """`lines` is [(item, units)]. The same item twice is one line."""
    if not lines:
        raise InventoryError(_("Add at least one item."))
    if store.branch_id != department.branch_id:
        raise InventoryError(_("%(store)s is at another branch.") % {"store": store})
    if needed_by and needed_by < timezone.localdate():
        raise InventoryError(_("The date it is needed by has already passed."))
    with tenant_context(store.tenant):
        requisition = Requisition.objects.create(
            tenant=store.tenant,
            number=DocumentSeries.take("requisition", tenant=store.tenant, branch=store.branch),
            store=store,
            department=department,
            needed_by=needed_by,
            reason=(reason or "").strip()[:200],
            asked_by=actor,
        )
        wanted = {}
        for item, units in lines:
            wanted[item] = wanted.get(item, 0) + units
        for item, units in wanted.items():
            RequisitionLine.objects.create(
                tenant=store.tenant, requisition=requisition, item=item, asked=units
            )
        return requisition


@transaction.atomic
def decide(requisition, *, quantities=None, approve=True, note="", actor=None):
    """Agree to all of it, less of it or none. `quantities` is {line pk: units}.

    Nobody agrees to their own request. That is the only check a store has, and it is
    worth nothing if the same person can do both halves.
    """
    with tenant_context(requisition.tenant):
        requisition = _lock(requisition)
        if requisition.status != RequisitionStatus.ASKED:
            raise InventoryError(_("That has already been decided."))
        if actor is not None and requisition.asked_by_id == actor.pk:
            raise InventoryError(_("You asked for this, so somebody else has to approve it."))
        note = (note or "").strip()[:200]
        if approve:
            _approve_lines(requisition, quantities or {})
            requisition.status = RequisitionStatus.APPROVED
        else:
            if not note:
                raise InventoryError(_("Say why it is refused."))
            requisition.status = RequisitionStatus.REFUSED
        requisition.decided_at, requisition.decided_by = timezone.now(), actor
        requisition.decision_note = note
        requisition.save(update_fields=["status", "decided_at", "decided_by", "decision_note", "updated_at"])
        return requisition


def _approve_lines(requisition, quantities):
    total = 0
    for line in requisition.lines.select_related("item"):
        units = quantities.get(line.pk, line.asked)
        if units > line.asked:
            raise InventoryError(
                _("They asked for %(asked)d of %(item)s. You cannot approve more.")
                % {"asked": line.asked, "item": line.item}
            )
        line.approved = units
        line.save(update_fields=["approved", "updated_at"])
        total += units
    if not total:
        raise InventoryError(_("Nothing is left on it. Refuse it instead."))


@transaction.atomic
def withdraw(requisition, *, actor=None):
    with tenant_context(requisition.tenant):
        requisition = _lock(requisition)
        if requisition.status not in (RequisitionStatus.ASKED, RequisitionStatus.APPROVED):
            raise InventoryError(_("It is too late to withdraw that."))
        requisition.status = RequisitionStatus.CANCELLED
        requisition.decided_at, requisition.decided_by = timezone.now(), actor
        requisition.save(update_fields=["status", "decided_at", "decided_by", "updated_at"])
        return requisition


@transaction.atomic
def issue(requisition, *, quantities, received_by_name, actor=None):
    """Hand over some or all of what was approved. `quantities` is {line pk: units}."""
    if not (received_by_name or "").strip():
        raise InventoryError(_("Write who collected it."))
    with tenant_context(requisition.tenant):
        requisition = _lock(requisition)
        if not requisition.can_issue:
            raise InventoryError(_("There is nothing to give out on that."))
        lines = [
            (line, quantities.get(line.pk) or 0)
            for line in requisition.lines.select_for_update(of=("self",)).select_related("item")
        ]
        if not any(units for _line, units in lines):
            raise InventoryError(_("Enter how many you are handing over."))
        branch = requisition.store.branch
        note = ItemIssue.objects.create(
            tenant=requisition.tenant,
            number=DocumentSeries.take("item_issue", tenant=requisition.tenant, branch=branch),
            requisition=requisition,
            received_by_name=received_by_name.strip()[:120],
            issued_by=actor,
        )
        for line, units in lines:
            if units:
                _hand_over(requisition, note, line, units, actor)
        still = any(line.outstanding for line, _units in lines)
        requisition.status = RequisitionStatus.PART if still else RequisitionStatus.CLOSED
        requisition.save(update_fields=["status", "updated_at"])
        return note


def _hand_over(requisition, note, line, units, actor):
    if units > line.outstanding:
        raise InventoryError(
            _("Only %(left)d of %(item)s is still owed to them.")
            % {"left": line.outstanding, "item": line.item}
        )
    out = move(
        requisition.store,
        line.item,
        -units,
        kind=ItemMoveKind.ISSUED,
        department=requisition.department,
        reference=note.number,
        actor=actor,
    )
    line.issued += units
    line.save(update_fields=["issued", "updated_at"])
    ItemIssueLine.objects.create(
        tenant=requisition.tenant, issue=note, item=line.item, quantity=units, unit_cost=out.unit_cost
    )


@transaction.atomic
def close_short(requisition, *, note, actor=None):
    """The rest is not coming. Stops it sitting on the store's list for ever."""
    if not (note or "").strip():
        raise InventoryError(_("Say why the rest is not coming."))
    with tenant_context(requisition.tenant):
        requisition = _lock(requisition)
        if requisition.status != RequisitionStatus.PART:
            raise InventoryError(_("Only one that is partly given out can be closed like this."))
        for line in requisition.lines.all():
            if line.outstanding:
                line.approved = line.issued
                line.save(update_fields=["approved", "updated_at"])
        requisition.status = RequisitionStatus.CLOSED
        requisition.decision_note = note.strip()[:200]
        requisition.save(update_fields=["status", "decision_note", "updated_at"])
        return requisition


# ------------------------------------------------------------------ stock counts


@transaction.atomic
def start_count(store, *, category=None, note="", actor=None):
    with tenant_context(store.tenant):
        if StockCount.objects.filter(store=store, status=CountStatus.OPEN).exists():
            raise InventoryError(_("A count is already going on in %(store)s.") % {"store": store})
        levels = ItemLevel.objects.filter(store=store, item__is_active=True)
        if category is not None:
            levels = levels.filter(item__category=category)
        items = [level.item for level in levels.select_related("item")]
        if not items:
            raise InventoryError(_("There is nothing there to count."))
        count = StockCount.objects.create(
            tenant=store.tenant,
            number=DocumentSeries.take("stock_count", tenant=store.tenant, branch=store.branch),
            store=store,
            category=category,
            note=(note or "").strip()[:200],
            started_by=actor,
        )
        StockCountLine.objects.bulk_create(
            StockCountLine(tenant=store.tenant, count=count, item=item) for item in items
        )
        return count


def _open_count(count):
    count = StockCount.objects.select_for_update(of=("self",)).get(pk=count.pk)
    if count.status != CountStatus.OPEN:
        raise InventoryError(_("That count is closed."))
    return count


@transaction.atomic
def record_count(count, *, figures, actor=None):
    """Save what was counted. `figures` is {line pk: (counted or None, reason)}.

    A line whose figure is unchanged keeps the book figure it was counted against, so
    saving the sheet a second time does not move the goalposts.
    """
    with tenant_context(count.tenant):
        count = _open_count(count)
        held = {level.item_id: level for level in ItemLevel.objects.filter(store=count.store)}
        for line in count.lines.all():
            if line.pk not in figures:
                continue
            counted, reason = figures[line.pk]
            if counted != line.counted:
                level = held.get(line.item_id)
                line.counted = counted
                line.book = None if counted is None else (level.quantity if level else 0)
                line.unit_cost = level.unit_cost if level else 0
                line.counted_by = actor
            line.reason = (reason or "").strip()[:200]
            line.save()
        return count


@transaction.atomic
def close_count(count, *, actor=None):
    """Accept the count: every difference becomes a movement in the ledger."""
    with tenant_context(count.tenant):
        count = _open_count(count)
        lines = list(count.lines.select_related("item"))
        if not any(line.counted is not None for line in lines):
            raise InventoryError(_("Nothing has been counted yet."))
        for line in lines:
            if line.variance and not line.reason:
                raise InventoryError(
                    _("%(item)s is out by %(n)+d. Write why.") % {"item": line.item, "n": line.variance}
                )
        for line in lines:
            if line.variance:
                move(
                    count.store,
                    line.item,
                    line.variance,
                    kind=ItemMoveKind.COUNTED,
                    reference=count.number,
                    note=line.reason,
                    actor=actor,
                )
        return _end_count(count, CountStatus.CLOSED, actor)


@transaction.atomic
def abandon_count(count, *, actor=None):
    with tenant_context(count.tenant):
        return _end_count(_open_count(count), CountStatus.CANCELLED, actor)


def _end_count(count, status, actor):
    count.status = status
    count.closed_at, count.closed_by = timezone.now(), actor
    count.save(update_fields=["status", "closed_at", "closed_by", "updated_at"])
    return count


# --------------------------------------------------------------------- questions


def low_stock(store):
    return list(ItemLevel.objects.filter(store=store).low().select_related("item__category", "item__unit"))


def stock_value(store):
    return money(sum(level.unit_cost * level.quantity for level in ItemLevel.objects.filter(store=store)))


def used_by_department(store, start, end):
    """What each department took, less what it handed back, at cost."""
    places = {}
    moves = ItemMove.objects.filter(
        store=store,
        kind__in=[ItemMoveKind.ISSUED, ItemMoveKind.RETURNED],
        moved_at__date__gte=start,
        moved_at__date__lte=end,
    ).select_related("department", "item__unit")
    for row in moves:
        items = places.setdefault(row.department, {})
        held = items.setdefault(row.item, {"item": row.item, "units": 0, "value": Decimal(0)})
        held["units"] -= row.quantity
        held["value"] -= row.unit_cost * row.quantity
    table = [
        {
            "department": department,
            "items": sorted(items.values(), key=lambda row: -row["value"]),
            "value": money(sum(row["value"] for row in items.values())),
        }
        for department, items in places.items()
    ]
    table.sort(key=lambda row: -row["value"])
    return table, money(sum(row["value"] for row in table))


def weekly_use(store, item, weeks=8):
    """Roughly how many go each week, for deciding how much to buy."""
    moves = ItemMove.objects.filter(
        store=store,
        item=item,
        kind__in=[ItemMoveKind.ISSUED, ItemMoveKind.RETURNED],
        moved_at__gte=timezone.now() - timedelta(weeks=weeks),
    )
    return round(-sum(moves.values_list("quantity", flat=True)) / weeks, 1)
