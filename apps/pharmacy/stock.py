"""Every change to what is on a shelf.

`move` is the only thing in the project that writes a `StockLevel` or a `StockMove`,
and it writes both or neither. If a shelf count and the ledger ever disagree, the fault
is in this file.

Stock leaves **first to expire, first out**. Nobody is asked to choose a batch, because
somebody in a hurry chooses the box at the front.
"""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries

from .models import (
    NEAR_EXPIRY_DAYS,
    Batch,
    MoveKind,
    ShelfRule,
    StockLevel,
    StockMove,
    StockTransfer,
    StockTransferLine,
    Store,
    TransferStatus,
)


class PharmacyError(ValidationError):
    """A refusal somebody at the counter can act on."""


def ensure_default_store(tenant, branch):
    """A hospital needs somewhere to put its first delivery."""
    with tenant_context(tenant):
        if Store.objects.exists():
            return False
        Store.objects.create(tenant=tenant, branch=branch, name="Main pharmacy", code="MAIN")
        if tenant.includes("emergency"):  # the theatre's own shelf, where there is a theatre
            Store.objects.create(tenant=tenant, branch=branch, name="Theatre store", code="OT", sells=False)
        return True


@transaction.atomic
def move(store, batch, quantity, *, kind, reference="", note="", actor=None):
    """Add `quantity` units of a batch to a store, or take them away when negative."""
    if not quantity:
        raise PharmacyError(_("Enter how many."))
    level, _made = StockLevel.objects.get_or_create(tenant=store.tenant, store=store, batch=batch)
    level = StockLevel.objects.select_for_update(of=("self",)).get(pk=level.pk)
    if level.quantity + quantity < 0:
        raise PharmacyError(
            _("Only %(left)d of %(batch)s left in %(store)s.")
            % {"left": level.quantity, "batch": batch, "store": store}
        )
    level.quantity += quantity
    level.save(update_fields=["quantity", "updated_at"])
    return StockMove.objects.create(
        tenant=store.tenant,
        store=store,
        batch=batch,
        kind=kind,
        quantity=quantity,
        balance=level.quantity,
        reference=reference[:60],
        note=(note or "").strip()[:200],
        moved_by=actor,
    )


def on_hand(store, medicine):
    """Units that could be given to somebody today. Expired stock is not stock."""
    return StockLevel.objects.usable().filter(store=store, batch__medicine=medicine).units()


def take(store, medicine, quantity, *, kind, reference="", note="", actor=None):
    """Take units off the shelf, first to expire first. Returns [(batch, units)].

    Call inside a transaction: the batches are locked while they are shared out.
    """
    if quantity is None or quantity < 1:
        raise PharmacyError(_("Enter how many %(medicine)s.") % {"medicine": medicine})
    levels = list(
        StockLevel.objects.select_for_update(of=("self",))
        .usable()
        .filter(store=store, batch__medicine=medicine)
        .select_related("batch__medicine")
        .first_to_expire()
    )
    if (available := sum(level.quantity for level in levels)) < quantity:
        raise PharmacyError(_short(store, medicine, quantity, available))
    taken, wanted = [], quantity
    for level in levels:
        units = min(level.quantity, wanted)
        move(store, level.batch, -units, kind=kind, reference=reference, note=note, actor=actor)
        taken.append((level.batch, units))
        wanted -= units
        if not wanted:
            break
    return taken


def take_batch(store, batch, quantity, *, kind, reference="", note="", actor=None):
    """Take units of one chosen batch: the person at the till picked it over the
    first-to-expire one (the customer wants the box with the longer date)."""
    if quantity is None or quantity < 1:
        raise PharmacyError(_("Enter how many %(medicine)s.") % {"medicine": batch.medicine})
    level = (
        StockLevel.objects.select_for_update(of=("self",)).usable().filter(store=store, batch=batch).first()
    )
    available = level.quantity if level else 0
    if available < quantity:
        raise PharmacyError(
            _("Batch %(batch)s: %(wanted)d asked for, %(available)d usable in %(store)s.")
            % {"batch": batch.batch_no, "wanted": quantity, "available": available, "store": store}
        )
    move(store, batch, -quantity, kind=kind, reference=reference, note=note, actor=actor)
    return [(batch, quantity)]


def _short(store, medicine, wanted, available):
    """Why there is not enough, and where there might be."""
    text = _("%(medicine)s: %(wanted)d asked for, %(available)d in %(store)s.") % {
        "medicine": medicine,
        "wanted": wanted,
        "available": available,
        "store": store,
    }
    others = (
        StockLevel.objects.usable()
        .filter(batch__medicine=medicine, store__is_active=True)
        .exclude(store=store)
        .values("store__name")
        .annotate(units=Sum("quantity"))
    )
    if others:
        places = ", ".join(f"{row['store__name']} {row['units']}" for row in others)
        text = f"{text} {_('Elsewhere')}: {places}."
    return text


# --------------------------------------------------------------------- by hand


@transaction.atomic
def add_opening_stock(
    store, *, medicine, batch_no, expires_on, units, sale_price, unit_cost=0, supplier=None, actor=None
):
    """What was already on the shelf the day the hospital started using this."""
    if expires_on < timezone.localdate():
        raise PharmacyError(_("That batch has already expired."))
    with tenant_context(store.tenant):
        batch = Batch(
            tenant=store.tenant,
            medicine=medicine,
            batch_no=batch_no.strip(),
            expires_on=expires_on,
            unit_cost=Decimal(unit_cost or 0),
            sale_price=sale_price,
            supplier=supplier,
        )
        batch.full_clean(exclude=["tenant"])
        batch.save()
        move(store, batch, units, kind=MoveKind.OPENING, actor=actor)
        return batch


@transaction.atomic
def write_off(store, batch, *, quantity, kind, note="", actor=None):
    """Throw stock away: expired, or broken."""
    if kind not in (MoveKind.EXPIRED, MoveKind.DAMAGED):
        raise PharmacyError(_("Say whether it expired or was damaged."))
    if kind == MoveKind.EXPIRED and not batch.is_expired:
        raise PharmacyError(_("%(batch)s has not expired.") % {"batch": batch})
    if kind == MoveKind.DAMAGED and not (note or "").strip():
        raise PharmacyError(_("Say what happened to it."))
    if quantity < 1:
        raise PharmacyError(_("Enter how many."))
    with tenant_context(store.tenant):
        return move(store, batch, -quantity, kind=kind, note=note, actor=actor)


@transaction.atomic
def recount(store, batch, *, counted, note="", actor=None):
    """Make the shelf say what somebody counted. The difference goes in the ledger."""
    if counted < 0:
        raise PharmacyError(_("A count cannot be below nought."))
    if not (note or "").strip():
        raise PharmacyError(_("Say why the count was different."))
    with tenant_context(store.tenant):
        level = StockLevel.objects.select_for_update(of=("self",)).filter(store=store, batch=batch).first()
        difference = counted - (level.quantity if level else 0)
        if not difference:
            raise PharmacyError(_("That is what the shelf already says."))
        return move(store, batch, difference, kind=MoveKind.COUNT, note=note, actor=actor)


# ------------------------------------------------------------------- transfers


@transaction.atomic
def send_transfer(*, from_store, to_store, lines, note="", actor=None):
    """`lines` is [(medicine, units)]. It is out of the first store from this moment."""
    if from_store.pk == to_store.pk:
        raise PharmacyError(_("Choose two different stores."))
    lines = [(medicine, units) for medicine, units in lines if units]
    if not lines:
        raise PharmacyError(_("Add at least one medicine."))
    tenant = from_store.tenant
    with tenant_context(tenant):
        transfer = StockTransfer.objects.create(
            tenant=tenant,
            number=DocumentSeries.take("stock_transfer", tenant=tenant, branch=from_store.branch),
            from_store=from_store,
            to_store=to_store,
            note=(note or "").strip()[:200],
            sent_by=actor,
        )
        for medicine, units in lines:
            for batch, part in take(
                from_store,
                medicine,
                units,
                kind=MoveKind.TRANSFER_OUT,
                reference=transfer.number,
                actor=actor,
            ):
                StockTransferLine.objects.create(tenant=tenant, transfer=transfer, batch=batch, quantity=part)
        return transfer


def _close_transfer(transfer, status, store, kind, actor):
    with tenant_context(transfer.tenant):
        transfer = StockTransfer.objects.select_for_update(of=("self",)).get(pk=transfer.pk)
        if transfer.status != TransferStatus.SENT:
            raise PharmacyError(_("That transfer is already closed."))
        for line in transfer.lines.select_related("batch__medicine"):
            move(store, line.batch, line.quantity, kind=kind, reference=transfer.number, actor=actor)
        transfer.status = status
        transfer.closed_at = timezone.now()
        transfer.closed_by = actor
        transfer.save(update_fields=["status", "closed_at", "closed_by", "updated_at"])
        return transfer


@transaction.atomic
def receive_transfer(transfer, *, actor=None):
    return _close_transfer(transfer, TransferStatus.RECEIVED, transfer.to_store, MoveKind.TRANSFER_IN, actor)


@transaction.atomic
def cancel_transfer(transfer, *, actor=None):
    """It never arrived, or was not wanted: back to where it came from."""
    return _close_transfer(
        transfer, TransferStatus.CANCELLED, transfer.from_store, MoveKind.TRANSFER_IN, actor
    )


# ---------------------------------------------------------------------- alerts


def low_stock(store):
    """Rules whose medicine is at or under its reorder level, emptiest first."""
    rules = (
        ShelfRule.objects.filter(store=store, reorder_level__gt=0, medicine__is_active=True)
        .select_related("medicine")
        .annotate(
            units=Sum(
                "medicine__batches__levels__quantity",
                filter=Q(
                    medicine__batches__levels__store=store,
                    medicine__batches__expires_on__gte=timezone.localdate(),
                ),
            )
        )
    )
    low = [rule for rule in rules if (rule.units or 0) <= rule.reorder_level]
    for rule in low:
        rule.units = rule.units or 0
    return sorted(low, key=lambda rule: rule.units / rule.reorder_level)


def expiring(store, days=NEAR_EXPIRY_DAYS):
    """Stock that runs out of time within `days`, and what has already run out."""
    until = timezone.localdate() + timedelta(days=days)
    return (
        StockLevel.objects.in_stock()
        .filter(store=store, batch__expires_on__lte=until)
        .select_related("batch__medicine", "batch__supplier")
        .first_to_expire()
    )


def value_at_cost(store):
    levels = StockLevel.objects.in_stock().filter(store=store).select_related("batch")
    return sum((level.quantity * level.batch.unit_cost for level in levels), Decimal(0)).quantize(
        Decimal("0.01")
    )
