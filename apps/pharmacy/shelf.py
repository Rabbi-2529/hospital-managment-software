"""Shelf work: what to order, clearing expired stock, counting the shelves, asking another store.

Every change to stock still goes through `stock.move`; this file decides what to move.
"""

from datetime import timedelta
from decimal import Decimal
from math import ceil

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries

from . import buying
from .models import (
    CountStatus,
    MoveKind,
    RequestStatus,
    SaleLine,
    ShelfRule,
    StockCount,
    StockCountLine,
    StockLevel,
    StockMove,
    TransferRequest,
    TransferRequestLine,
    money,
)
from .stock import PharmacyError, low_stock, move, send_transfer, write_off

#: How far back sales are looked at, and how many days an order should last.
SALES_DAYS = 30
COVER_DAYS = 30


# ---------------------------------------------------------------- what to order


def sold_per_day(store, medicine_ids, days=SALES_DAYS):
    since = timezone.now() - timedelta(days=days)
    rows = (
        SaleLine.objects.filter(sale__store=store, sale__sold_at__gte=since, medicine_id__in=medicine_ids)
        .values("medicine_id")
        .annotate(n=Sum("quantity"))
    )
    return {row["medicine_id"]: Decimal(row["n"]) / days for row in rows}


def suggested(rule, per_day):
    """Units to order for one shelf rule: enough to last `COVER_DAYS` at the recent rate,
    and never less than the rule's own reorder quantity."""
    usual = rule.reorder_quantity or rule.reorder_level * 2
    by_sales = ceil(per_day * COVER_DAYS) - (rule.units or 0)
    return max(usual, by_sales, 1)


def running_out(store):
    """`stock.low_stock`, each rule carrying how fast it sells and what to order."""
    rules = low_stock(store)
    rates = sold_per_day(store, [rule.medicine_id for rule in rules])
    for rule in rules:
        rule.per_day = rates.get(rule.medicine_id, Decimal(0)).quantize(Decimal("0.1"))
        rule.suggested = suggested(rule, rates.get(rule.medicine_id, Decimal(0)))
        rule.days_left = int(rule.units / rule.per_day) if rule.per_day else None
    return rules


# -------------------------------------------------------------------- expiry


@transaction.atomic
def clear_expired(store, level_ids, *, actor=None):
    """Write off everything left of the chosen expired batches. Returns (batches, value at cost)."""
    levels = list(
        StockLevel.objects.expired().filter(store=store, pk__in=level_ids).select_related("batch__medicine")
    )
    if not levels:
        raise PharmacyError(_("Tick the expired batches to write off."))
    value = Decimal(0)
    for level in levels:
        value += level.quantity * level.batch.unit_cost
        write_off(store, level.batch, quantity=level.quantity, kind=MoveKind.EXPIRED, actor=actor)
    return len(levels), money(value)


@transaction.atomic
def send_back(store, level_ids, *, reason, actor=None):
    """Return everything left of the chosen batches to whoever supplied each. One note each."""
    levels = list(StockLevel.objects.in_stock().filter(store=store, pk__in=level_ids).select_related("batch"))
    if not levels:
        raise PharmacyError(_("Tick the batches to send back."))
    nobody = [str(level.batch) for level in levels if level.batch.supplier_id is None]
    if nobody:
        raise PharmacyError(
            _("Nobody knows who supplied %(batches)s. Write those off instead.")
            % {"batches": ", ".join(nobody)}
        )
    return [
        buying.return_to_supplier(store, level.batch, quantity=level.quantity, reason=reason, actor=actor)
        for level in levels
    ]


def written_off(store, start, end):
    """Stock thrown away between two days, expired or damaged, at what it cost."""
    moves = (
        StockMove.objects.filter(
            store=store,
            kind__in=[MoveKind.EXPIRED, MoveKind.DAMAGED],
            moved_at__date__gte=start,
            moved_at__date__lte=end,
        )
        .select_related("batch__medicine", "moved_by")
        .order_by("moved_at")
    )
    rows = [{"move": m, "units": -m.quantity, "value": money(-m.quantity * m.batch.unit_cost)} for m in moves]
    by_kind = {}
    for row in rows:
        by_kind.setdefault(row["move"].get_kind_display(), Decimal(0))
        by_kind[row["move"].get_kind_display()] += row["value"]
    return {
        "rows": rows,
        "total": money(sum((row["value"] for row in rows), Decimal(0))),
        "by_kind": {kind: money(value) for kind, value in by_kind.items()},
    }


# -------------------------------------------------------------------- counts


@transaction.atomic
def start_count(store, *, rack="", note="", actor=None):
    """A count sheet of every batch on the shelves (or on one rack), with what the books say now."""
    rack = (rack or "").strip()
    with tenant_context(store.tenant):
        if StockCount.objects.filter(store=store, rack__iexact=rack, status=CountStatus.COUNTING).exists():
            raise PharmacyError(_("That is being counted already. Finish or cancel that count first."))
        levels = StockLevel.objects.in_stock().filter(store=store)
        if rack:
            on_rack = ShelfRule.objects.filter(store=store, rack__iexact=rack).values_list(
                "medicine_id", flat=True
            )
            levels = levels.filter(batch__medicine_id__in=list(on_rack))
        levels = list(levels.select_related("batch"))
        if not levels:
            raise PharmacyError(_("There is nothing on those shelves to count."))
        count = StockCount.objects.create(
            tenant=store.tenant,
            number=DocumentSeries.take("pharmacy_count", tenant=store.tenant, branch=store.branch),
            store=store,
            rack=rack,
            note=(note or "").strip()[:200],
            started_by=actor,
        )
        StockCountLine.objects.bulk_create(
            StockCountLine(tenant=store.tenant, count=count, batch=level.batch, expected=level.quantity)
            for level in levels
        )
        return count


def keep_counts(count, counted):
    """`counted` is {line id: units or None}. Saved as people go, so a long count is not lost."""
    if count.status != CountStatus.COUNTING:
        raise PharmacyError(_("That count is closed."))
    lines = {line.pk: line for line in count.lines.all()}
    changed = []
    for pk, units in counted.items():
        line = lines.get(pk)
        if line is None:
            continue
        if units is not None and units < 0:
            raise PharmacyError(_("A count cannot be below nought."))
        if line.counted != units:
            line.counted = units
            changed.append(line)
    StockCountLine.objects.bulk_update(changed, ["counted"])
    return len(changed)


@transaction.atomic
def post_count(count, *, actor=None):
    """Move each counted batch by what was found or missing. Lines nobody counted stay as they are."""
    count = StockCount.objects.select_for_update(of=("self",)).get(pk=count.pk)
    if count.status != CountStatus.COUNTING:
        raise PharmacyError(_("That count is closed."))
    lines = [line for line in count.lines.select_related("batch") if line.counted is not None]
    if not lines:
        raise PharmacyError(_("Nothing has been counted yet."))
    found = missing = Decimal(0)
    note = _("Count %(number)s") % {"number": count.number}
    for line in lines:
        difference = line.difference
        if not difference:
            continue
        if difference < 0:
            # Sold since the count began is gone already; only what is still on the books can go.
            held = StockLevel.objects.filter(store=count.store, batch=line.batch).values_list(
                "quantity", flat=True
            )
            difference = -min(-difference, next(iter(held), 0))
            if not difference:
                continue
        move(
            count.store,
            line.batch,
            difference,
            kind=MoveKind.COUNT,
            reference=count.number,
            note=note,
            actor=actor,
        )
        value = difference * line.batch.unit_cost
        if difference > 0:
            found += value
        else:
            missing -= value
    count.status = CountStatus.POSTED
    count.posted_at, count.posted_by = timezone.now(), actor
    count.found_value, count.missing_value = money(found), money(missing)
    count.save()
    return count


def cancel_count(count):
    if count.status != CountStatus.COUNTING:
        raise PharmacyError(_("That count is closed."))
    count.status = CountStatus.CANCELLED
    count.save(update_fields=["status", "updated_at"])


# ------------------------------------------------------------------ requests


@transaction.atomic
def ask(*, wanted_at, asked_of, lines, note="", actor=None):
    """`lines` is [(medicine, units)]: what `wanted_at` would like `asked_of` to send."""
    if wanted_at.pk == asked_of.pk:
        raise PharmacyError(_("Choose two different stores."))
    lines = [(medicine, units) for medicine, units in lines if units]
    if not lines:
        raise PharmacyError(_("Add at least one medicine."))
    tenant = wanted_at.tenant
    with tenant_context(tenant):
        request = TransferRequest.objects.create(
            tenant=tenant,
            number=DocumentSeries.take("stock_request", tenant=tenant, branch=wanted_at.branch),
            wanted_at=wanted_at,
            asked_of=asked_of,
            note=(note or "").strip()[:200],
            asked_by=actor,
        )
        TransferRequestLine.objects.bulk_create(
            TransferRequestLine(tenant=tenant, request=request, medicine=medicine, units=units)
            for medicine, units in lines
        )
        return request


def _open(request):
    request = TransferRequest.objects.select_for_update(of=("self",)).get(pk=request.pk)
    if request.status != RequestStatus.OPEN:
        raise PharmacyError(_("%(number)s has been answered already.") % {"number": request.number})
    return request


@transaction.atomic
def answer(request, sending, *, actor=None):
    """Send what can be spared: `sending` is {line id: units}. Nought on every line is a refusal."""
    request = _open(request)
    lines = list(request.lines.select_related("medicine"))
    parts = []
    for line in lines:
        units = int(sending.get(line.pk) or 0)
        if units < 0 or units > line.units:
            raise PharmacyError(
                _("%(medicine)s: between nought and %(n)d.") % {"medicine": line.medicine, "n": line.units}
            )
        line.sent = units
        if units:
            parts.append((line.medicine, units))
    if not parts:
        raise PharmacyError(_("Nothing is being sent. Refuse it instead, and say why."))
    request.transfer = send_transfer(
        from_store=request.asked_of,
        to_store=request.wanted_at,
        lines=parts,
        note=str(_("For %(number)s") % {"number": request.number}),
        actor=actor,
    )
    TransferRequestLine.objects.bulk_update(lines, ["sent"])
    request.status = RequestStatus.SENT
    request.answered_at, request.answered_by = timezone.now(), actor
    request.save()
    return request


@transaction.atomic
def refuse(request, *, answer_note, actor=None):
    if not (answer_note or "").strip():
        raise PharmacyError(_("Say why it cannot be sent."))
    request = _open(request)
    request.status = RequestStatus.REFUSED
    request.answer = answer_note.strip()[:200]
    request.answered_at, request.answered_by = timezone.now(), actor
    request.save()
    return request


@transaction.atomic
def withdraw(request, *, actor=None):
    request = _open(request)
    request.status = RequestStatus.CANCELLED
    request.answered_at, request.answered_by = timezone.now(), actor
    request.save()
    return request
