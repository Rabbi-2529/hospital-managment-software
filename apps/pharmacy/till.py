"""What the full-screen till asks the server: medicines to show, and the sale it rings up.

The till prices a basket in the browser, batch by batch, the way `selling.sell` will, and
sends the total it showed. If the two differ, the sale is refused (see `selling`).
"""

from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext_lazy as _

from apps.billing import cash
from apps.masters.models import DiscountReason, Medicine, PaymentKind, PaymentMode

from . import offers
from .models import Batch, Customer, HeldCart, PackUnit, Quotation, Sale, SaleLine, StockLevel, money
from .selling import sell
from .stock import PharmacyError

#: How many medicines a search or the best-seller grid shows.
SHOWN = 12
BEST_SELLER_DAYS = 30
MOST_LINES = 60


def item(medicine, store, promotions=None):
    """One medicine as the till draws and prices it: its packs, its usable batches, its offer."""
    levels = (
        StockLevel.objects.usable()
        .filter(store=store, batch__medicine=medicine)
        .select_related("batch")
        .first_to_expire()
    )
    return _row(medicine, [_batch(level) for level in levels], promotions)


def _batch(level):
    return {
        "id": level.batch_id,
        "no": level.batch.batch_no,
        "expires": f"{level.batch.expires_on:%m/%Y}",
        "price": str(level.batch.sale_price),
        "units": level.quantity,
    }


def _row(medicine, batches, promotions):
    packs = {PackUnit.PIECE: 1}
    if medicine.strip_size and medicine.strip_size > 1:
        packs[PackUnit.STRIP] = medicine.strip_size
    if medicine.units_per_pack and medicine.units_per_pack > 1:
        packs[PackUnit.BOX] = medicine.units_per_pack
    return {
        "id": medicine.pk,
        "name": medicine.label,
        "generic": medicine.generic_name,
        "form": medicine.get_dose_form_display(),
        "maker": medicine.manufacturer,
        "controlled": medicine.is_controlled,
        "code": medicine.scan_code,
        "available": sum(batch["units"] for batch in batches),
        "packs": [
            {"unit": unit, "label": str(PackUnit(unit).label), "pieces": n} for unit, n in packs.items()
        ],
        "batches": batches,
        "promo": _promo(medicine, promotions),
    }


def _promo(medicine, promotions):
    found = offers.best(medicine, offers.running() if promotions is None else promotions)
    return {"id": found.pk, "name": found.name, "percent": str(found.percent)} if found else None


def search(store, term):
    """Medicines matching every word, those in stock first; or the one a scan names."""
    term = (term or "").strip()
    medicines = Medicine.objects.active()
    scanned = medicines.scanned(term)
    if scanned is not None:
        return [item(scanned, store)]
    for word in term.split():
        medicines = medicines.filter(
            Q(brand_name__icontains=word) | Q(generic_name__icontains=word) | Q(manufacturer__icontains=word)
        )
    in_stock = set(
        StockLevel.objects.usable()
        .filter(store=store)
        .values_list("batch__medicine_id", flat=True)
        .distinct()
    )
    found = sorted(medicines.order_by("brand_name")[:60], key=lambda m: (m.pk not in in_stock, m.brand_name))
    promotions = offers.running()
    return [item(medicine, store, promotions) for medicine in found[:SHOWN]]


def _top(store, n):
    since = timezone.now() - timedelta(days=BEST_SELLER_DAYS)
    top = (
        SaleLine.objects.filter(sale__store=store, sale__sold_at__gte=since)
        .values("medicine_id")
        .annotate(units=Sum("quantity"))
        .order_by("-units")[:n]
    )
    return [row["medicine_id"] for row in top]


def best_sellers(store):
    """What this store sold most of lately, still on its shelves: the grid an empty search shows."""
    wanted = _top(store, SHOWN * 2)
    if len(wanted) < SHOWN:
        # A new shop has sold nothing yet: show what is on its shelves.
        held = (
            StockLevel.objects.usable()
            .filter(store=store)
            .exclude(batch__medicine_id__in=wanted)
            .order_by("batch__medicine__brand_name")
            .values_list("batch__medicine_id", flat=True)
            .distinct()
        )
        wanted += list(held[: SHOWN - len(wanted)])
    medicines = {m.pk: m for m in Medicine.objects.active().filter(pk__in=wanted)}
    promotions = offers.running()
    found = [item(medicines[pk], store, promotions) for pk in wanted if pk in medicines]
    return [row for row in found if row["available"]][:SHOWN]


def offline_copy(store):
    """What the till keeps for when the line goes: every medicine on this store's shelves.

    One query for the lot, not one a medicine: a shop has a few thousand lines and the till
    fetches this again every few minutes.
    """
    levels = (
        StockLevel.objects.usable()
        .filter(store=store, batch__medicine__is_active=True)
        .select_related("batch__medicine")
        .first_to_expire()
    )
    found = {}
    for level in levels:
        medicine = level.batch.medicine
        found.setdefault(medicine.pk, (medicine, []))[1].append(_batch(level))
    promotions = offers.running()
    medicines = [_row(medicine, batches, promotions) for medicine, batches in found.values()]
    for row, (medicine, _batches) in zip(medicines, found.values(), strict=True):
        # What a scan or a search may match when there is nobody to ask.
        row["codes"] = [code for code in (medicine.barcode, medicine.code, medicine.scan_code) if code]
    medicines.sort(key=lambda row: row["name"].lower())
    return {
        "store": store.pk,
        "at": timezone.now().isoformat(),
        "medicines": medicines,
        "best": [pk for pk in _top(store, SHOWN * 2) if pk in found][:SHOWN],
    }


#: A till sends what it sold without internet this many at a time.
OFFLINE_BATCH = 20
#: How far ahead of the server a till's clock may be, and how old a sale it may still send.
CLOCK_AHEAD = timedelta(minutes=10)
OFFLINE_DAYS = 7


def take_offline(store, rows, *, actor):
    """Sales the till made without internet, oldest first. Each is answered on its own.

    A sale sent twice (the answer was lost on the way back) is found by the till's own id and
    the first one is given back: nothing is sold twice. A refused one stays on the till with
    the reason, for somebody to sort out; it does not stop the rest.
    """
    if not isinstance(rows, list):
        rows = []
    return [_take_one(store, row if isinstance(row, dict) else {}, actor) for row in rows[:OFFLINE_BATCH]]


def _taken(ref, sale, again=False):
    return {"ref": ref, "ok": True, "sale": sale.pk, "number": sale.number, "again": again}


def _take_one(store, row, actor):
    ref = str(row.get("ref") or "").strip()[:40]
    if not ref:
        return {"ref": "", "ok": False, "error": str(_("The till sent a sale without its number."))}
    found = Sale.objects.filter(client_ref=ref).first()
    if found is not None:
        return _taken(ref, found, again=True)
    try:
        sale = _sell_offline(store, row, ref, actor)
    except IntegrityError:
        # The same sale, sent from a second tab at the same moment: the other one won.
        found = Sale.objects.filter(client_ref=ref).first()
        if found is None:
            raise
        return _taken(ref, found, again=True)
    except ValidationError as exc:
        said = " ".join(exc.messages)
        return {"ref": ref, "ok": False, "error": said}
    return _taken(ref, sale)


def _sold_at(value):
    when = parse_datetime(str(value or ""))
    if when is None or timezone.is_naive(when):
        raise PharmacyError(_("The sale has no time on it."))
    now = timezone.now()
    if when > now + CLOCK_AHEAD or when < now - timedelta(days=OFFLINE_DAYS):
        raise PharmacyError(_("The sale's time is wrong. Check this computer's clock."))
    return min(when, now)


def _sell_offline(store, row, ref, actor):
    data = row.get("sale") if isinstance(row.get("sale"), dict) else {}
    if (
        data.get("customer")
        or data.get("quotation")
        or _decimal(data.get("due"))
        or _whole(data.get("points") or 0)
    ):
        raise PharmacyError(_("A sale made without internet cannot use a customer's account or points."))
    sold_at = _sold_at(row.get("sold_at"))
    shift = cash.current_shift(actor)
    if shift is None:
        raise PharmacyError(_("Open the register, then send the sales made without internet."))
    with transaction.atomic():
        return sell(
            store,
            read_lines(data.get("lines")),
            customer_name=str(data.get("customer_name") or ""),
            customer_phone=str(data.get("customer_phone") or ""),
            prescribed_by=str(data.get("prescribed_by") or ""),
            discount=_decimal(data.get("discount")),
            discount_reason=_reason(data),
            payments=read_payments(data.get("payments")),
            expected_total=(
                _decimal(data.get("expected_total")) if data.get("expected_total") not in (None, "") else None
            ),
            rx_seen=bool(data.get("rx_seen")),
            shift=shift,
            client_ref=ref,
            sold_at=sold_at,
            offline=True,
            actor=actor,
        )


def _reason(data):
    if not data.get("discount_reason"):
        return None
    return DiscountReason.objects.active().filter(pk=_whole(data["discount_reason"])).first()


def modes():
    """How a till customer may pay: not on account, which needs a patient's bill."""
    return list(PaymentMode.objects.active().exclude(kind=PaymentKind.CREDIT))


def _decimal(value, default="0"):
    try:
        return Decimal(str(value if value not in (None, "") else default))
    except InvalidOperation as exc:
        raise PharmacyError(_("“%(value)s” is not a number.") % {"value": value}) from exc


def _whole(value):
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise PharmacyError(_("“%(value)s” is not a whole number.") % {"value": value}) from exc


def read_lines(rows):
    """The basket as the till sent it: [{medicine, count, sold_as, batch, discount_percent}]."""
    if not isinstance(rows, list) or not rows:
        raise PharmacyError(_("Add at least one medicine."))
    if len(rows) > MOST_LINES:
        raise PharmacyError(_("That is more lines than one sale takes."))
    medicines = Medicine.objects.in_bulk([_whole(row.get("medicine")) for row in rows])
    lines = []
    for row in rows:
        medicine = medicines.get(_whole(row.get("medicine")))
        if medicine is None:
            raise PharmacyError(_("A medicine in the basket is no longer on the list."))
        sold_as = row.get("sold_as") or PackUnit.PIECE
        pieces = {
            PackUnit.PIECE: 1,
            PackUnit.STRIP: medicine.strip_size,
            PackUnit.BOX: medicine.units_per_pack,
        }
        if sold_as not in pieces or not pieces[sold_as]:
            raise PharmacyError(_("%(medicine)s is not sold that way.") % {"medicine": medicine})
        count = _whole(row.get("count"))
        if count < 1:
            raise PharmacyError(_("Enter how many %(medicine)s.") % {"medicine": medicine})
        batch = None
        if row.get("batch"):
            batch = Batch.objects.filter(pk=_whole(row["batch"]), medicine=medicine).first()
            if batch is None:
                raise PharmacyError(_("That batch is not of %(medicine)s.") % {"medicine": medicine})
        lines.append(
            {
                "medicine": medicine,
                "quantity": count * pieces[sold_as],
                "sold_as": sold_as,
                "batch": batch,
                "discount_percent": _decimal(row.get("discount_percent")),
                "prescription_item": None,
            }
        )
    return lines


def read_payments(rows):
    if not isinstance(rows, list):
        raise PharmacyError(_("Choose how they are paying."))
    allowed = {mode.pk: mode for mode in modes()}
    payments = []
    for row in rows:
        amount = _decimal(row.get("amount"))
        if not amount:
            continue
        mode = allowed.get(_whole(row.get("mode")))
        if mode is None:
            raise PharmacyError(_("Choose how they are paying."))
        payments.append({"mode": mode, "amount": amount, "reference": str(row.get("reference") or "")})
    return payments


def ring_up(store, data, *, actor):
    """Sell what the till sent. There must be an open register to put the money in."""
    shift = cash.current_shift(actor)
    if shift is None:
        raise PharmacyError(_("Open the register first, so the money is counted against it."))
    reason = _reason(data)
    ref = str(data.get("ref") or "").strip()[:40]
    if ref:
        # Pressed twice, or the answer was lost: the first sale is the one.
        found = Sale.objects.filter(client_ref=ref).first()
        if found is not None:
            return found
    customer = quotation = None
    if data.get("customer"):
        customer = Customer.objects.active().filter(pk=_whole(data["customer"])).first()
        if customer is None:
            raise PharmacyError(_("That customer is no longer on the list."))
    if data.get("quotation"):
        quotation = Quotation.objects.filter(pk=_whole(data["quotation"]), store=store).first()
    return sell(
        store,
        read_lines(data.get("lines")),
        customer_name=str(data.get("customer_name") or ""),
        customer_phone=str(data.get("customer_phone") or ""),
        prescribed_by=str(data.get("prescribed_by") or ""),
        discount=_decimal(data.get("discount")),
        discount_reason=reason,
        payments=read_payments(data.get("payments")),
        expected_total=(
            _decimal(data.get("expected_total")) if data.get("expected_total") not in (None, "") else None
        ),
        rx_seen=bool(data.get("rx_seen")),
        shift=shift,
        customer=customer,
        due=_decimal(data.get("due")),
        points=_whole(data.get("points") or 0),
        quotation=quotation,
        client_ref=ref,
        actor=actor,
    )


def hold(store, data, *, actor):
    lines = data.get("lines")
    read_lines(lines)  # nothing kept that could not be sold
    return HeldCart.objects.create(
        tenant=store.tenant,
        store=store,
        held_by=actor,
        label=str(data.get("label") or "")[:80],
        lines=[
            {key: row.get(key) for key in ("medicine", "count", "sold_as", "batch", "discount_percent")}
            for row in lines
        ],
    )


def recall(cart, store):
    """A basket put aside, back on the till, priced as the shelves are now. It is not kept."""
    lines = expand(cart.lines, store)
    cart.delete()
    return lines


def expand(rows, store):
    """Kept lines (a basket put aside, a quotation) with each medicine as the till draws it."""
    medicines = Medicine.objects.in_bulk([row["medicine"] for row in rows])
    promotions = offers.running()
    keys = ("medicine", "count", "sold_as", "batch", "discount_percent")
    return [
        {**{key: row.get(key) for key in keys}, "item": item(medicines[row["medicine"]], store, promotions)}
        for row in rows
        if row["medicine"] in medicines
    ]


def figures(shift):
    """The register's own sums for its report: what went through the till, besides the money."""
    sales = shift.pharmacy_sales.all()
    sums = sales.aggregate(
        cart_discount=Sum("discount"),
        vat=Sum("vat"),
        rounding=Sum("rounding"),
        total=Sum("total"),
        due=Sum("due"),
        points_paid=Sum("points_paid"),
    )
    lines = SaleLine.objects.filter(sale__in=sales)
    line_discount = lines.aggregate(n=Sum("discount"))["n"]
    dues = shift.due_payments.all()
    return {
        "dues": money(dues.aggregate(n=Sum("amount"))["n"]),
        "due_count": dues.count(),
        "on_account": money(sums["due"]),
        "points_paid": money(sums["points_paid"]),
        "sales": sales.count(),
        "lines": lines.count(),
        "discount": money((sums["cart_discount"] or 0) + (line_discount or 0)),
        "vat": money(sums["vat"]),
        "rounding": money(sums["rounding"]),
        "total": money(sums["total"]),
        "money": cash.shift_figures(shift),
    }
