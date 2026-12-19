"""The reports a medicine shop reads, from MediPOS, that the hospital had no copy of.

Each asks the pharmacy for its figures as the other pharmacy reports do: what was charged is
the sale's total, what it cost is the cost kept on each line when it was sold, and what a
customer owes is `Customer.balance`.
"""

from collections import defaultdict
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.billing.models import CashShift
from apps.core.numbered import money
from apps.pharmacy import reports as pharmacy
from apps.pharmacy.models import (
    Customer,
    CustomerPayment,
    GoodsReceiptLine,
    Sale,
    SaleLine,
    SaleReturn,
    StockLevel,
    Supplier,
)

from .kit import DAY, MONEY, NUMBER, PERCENT, PHARMACY, Chart, Column, Sheet, add_up, percent, report
from .library import PHARMACY_PERM, _bars, _by_day, _days, stores_here

ZERO = Decimal(0)


def _sales(f):
    """Over the counter: what a shop sells. Medicines charged to a ward bed are billing's."""
    return Sale.objects.filter(admission__isnull=True, **f.within("sold_at"), **f.here("store__branch"))


def _cost(lines):
    """What the medicines sold cost, at the cost of the batch each came from."""
    total = ZERO
    for row in lines.values("quantity", "unit_cost"):
        total += row["quantity"] * row["unit_cost"]
    return money(total)


@report(
    "shop_days",
    _("The shop day by day"),
    PHARMACY,
    PHARMACY_PERM,
    about=_("Bills, discounts, VAT, what was left on account, returns and the profit."),
)
def shop_days(f):
    sales = _sales(f)
    figures = {
        "bills": _by_day(sales, "sold_at"),
        "discount": _by_day(sales, "sold_at", Sum("discount")),
        "vat": _by_day(sales, "sold_at", Sum("vat")),
        "total": _by_day(sales, "sold_at", Sum("total")),
        "due": _by_day(sales, "sold_at", Sum("due")),
    }
    returns = SaleReturn.objects.filter(
        sale__admission__isnull=True, **f.within("returned_at"), **f.here("sale__store__branch")
    )
    back = _by_day(returns, "returned_at", Sum("refund"))
    cost = defaultdict(Decimal)
    lines = SaleLine.objects.filter(sale__in=sales).values("sale__sold_at", "quantity", "unit_cost")
    for row in lines:
        cost[timezone.localtime(row["sale__sold_at"]).date()] += row["quantity"] * row["unit_cost"]
    rows = []
    for day in f.period.days:
        row = {"day": day, "bills": figures["bills"].get(day, 0)}
        for key in ("discount", "vat", "total", "due"):
            row[key] = money(figures[key].get(day))
        row["back"] = money(back.get(day))
        row["cost"] = money(cost.get(day))
        # VAT is the government's: it is not the shop's to count as profit.
        row["profit"] = row["total"] - row["vat"] - row["back"] - row["cost"]
        rows.append(row)
    return Sheet(
        [
            Column("day", _("Day"), DAY),
            Column("bills", _("Bills"), NUMBER),
            Column("discount", _("Discount"), MONEY),
            Column("vat", _("VAT"), MONEY),
            Column("total", _("Sold"), MONEY),
            Column("due", _("Left on account"), MONEY),
            Column("back", _("Brought back"), MONEY),
            Column("cost", _("What it cost"), MONEY),
            Column("profit", _("Profit"), MONEY),
        ],
        rows,
        add_up(rows, "bills", "discount", "vat", "total", "due", "back", "cost", "profit"),
        Chart(_("Profit"), _days(f.period), [row["profit"] for row in rows]),
        note=_("Profit is what was sold, less VAT, what was brought back and what it cost."),
    )


@report(
    "shop_payments",
    _("How customers paid"),
    PHARMACY,
    PHARMACY_PERM,
    about=_("Cash, card, bKash and the rest; what went on account and what points paid."),
)
def shop_payments(f):
    sales = _sales(f)
    rows = [
        {"way": row["mode"], "amount": row["amount"]}
        for row in sorted(pharmacy.money_by_mode(sales), key=lambda row: -row["amount"])
    ]
    paid = sales.aggregate(due=Sum("due"), points=Sum("points_paid"))
    for label, key in ((_("Left on account"), "due"), (_("Paid with points"), "points")):
        if paid[key]:
            rows.append({"way": str(label), "amount": money(paid[key])})
    payments = CustomerPayment.objects.filter(**f.within("received_at"), **f.here("store__branch"))
    collected = money(payments.aggregate(n=Sum("amount"))["n"])
    whole = sum((row["amount"] for row in rows), ZERO)
    for row in rows:
        row["share"] = percent(row["amount"], whole)
    return Sheet(
        [
            Column("way", _("Way of paying")),
            Column("amount", _("Amount"), MONEY),
            Column("share", _("Share"), PERCENT),
        ],
        rows,
        add_up(rows, "amount"),
        _bars(_("Amount"), rows, "way", "amount"),
        headlines=[(_("Dues collected"), collected)] if collected else [],
    )


@report(
    "shop_bills",
    _("Profit on each bill"),
    PHARMACY,
    PHARMACY_PERM,
    about=_("Every bill, what it cost and what it made."),
)
def shop_bills(f):
    sales = _sales(f).select_related("sold_by").prefetch_related("lines").order_by("sold_at")
    rows = []
    for sale in sales:
        cost = money(sum((line.quantity * line.unit_cost for line in sale.lines.all()), ZERO))
        earned = sale.total - sale.vat
        rows.append(
            {
                "number": sale.number,
                "when": timezone.localtime(sale.sold_at).date(),
                "customer": sale.customer_name,
                "by": sale.sold_by.full_name if sale.sold_by else "",
                "total": sale.total,
                "cost": cost,
                "profit": earned - cost,
                "percent": percent(earned - cost, earned),
            }
        )
    total = add_up(rows, "total", "cost", "profit")
    total["percent"] = percent(total["profit"], total["total"])
    return Sheet(
        [
            Column("number", _("Bill")),
            Column("when", _("Day"), DAY),
            Column("customer", _("Customer")),
            Column("by", _("Sold by")),
            Column("total", _("Total"), MONEY),
            Column("cost", _("What it cost"), MONEY),
            Column("profit", _("Profit"), MONEY),
            Column("percent", _("Margin (%)"), PERCENT),
        ],
        rows,
        total,
    )


@report(
    "shop_staff",
    _("Sales by who sold them"),
    PHARMACY,
    PHARMACY_PERM,
    about=_("Bills, takings, discounts given and the average bill, person by person."),
)
def shop_staff(f):
    found = (
        _sales(f)
        .values("sold_by__full_name")
        .annotate(bills=Count("pk"), total=Sum("total"), discount=Sum("discount"))
        .order_by("-total")
    )
    rows = [
        {
            "name": row["sold_by__full_name"] or str(_("Nobody now")),
            "bills": row["bills"],
            "total": money(row["total"]),
            "discount": money(row["discount"]),
            "average": money(Decimal(row["total"] or 0) / row["bills"]) if row["bills"] else ZERO,
        }
        for row in found
    ]
    return Sheet(
        [
            Column("name", _("Name")),
            Column("bills", _("Bills"), NUMBER),
            Column("total", _("Sold"), MONEY),
            Column("discount", _("Discount given"), MONEY),
            Column("average", _("Average bill"), MONEY),
        ],
        rows,
        add_up(rows, "bills", "total", "discount"),
        _bars(_("Sold"), rows, "name", "total"),
    )


@report(
    "shop_registers",
    _("Cash registers"),
    PHARMACY,
    PHARMACY_PERM,
    about=_("Each drawer: who had it, what it should have held and what was counted."),
)
def shop_registers(f):
    shifts = (
        CashShift.objects.filter(**f.within("opened_at"), **f.here())
        .filter(Q(pharmacy_sales__isnull=False) | Q(due_payments__isnull=False))
        .distinct()
        .select_related("user")
        .order_by("opened_at")
    )
    rows = []
    for shift in shifts:
        rows.append(
            {
                "number": shift.number,
                "who": shift.user.full_name,
                "opened": timezone.localtime(shift.opened_at).date(),
                "float": shift.opening_cash,
                "sold": money(shift.pharmacy_sales.aggregate(n=Sum("total"))["n"]),
                "expected": shift.expected_cash,
                "counted": shift.counted_cash,
                "difference": shift.difference if shift.closed_at else None,
            }
        )
    return Sheet(
        [
            Column("number", _("Register")),
            Column("who", _("Who")),
            Column("opened", _("Opened"), DAY),
            Column("float", _("Float"), MONEY),
            Column("sold", _("Medicines sold"), MONEY),
            Column("expected", _("Should hold"), MONEY),
            Column("counted", _("Counted"), MONEY),
            Column("difference", _("Over or short"), MONEY),
        ],
        rows,
        add_up(rows, "sold"),
        note=_("A register still open has no count yet."),
    )


@report(
    "shop_customers",
    _("What customers owe"),
    PHARMACY,
    PHARMACY_PERM,
    about=_("Every shop customer with something on account, and their points."),
    has_period=False,
)
def shop_customers(f):
    rows = []
    for customer in Customer.objects.order_by("name"):
        balance = customer.balance
        if not balance and not customer.points:
            continue
        rows.append(
            {
                "name": customer.name,
                "phone": customer.phone,
                "limit": customer.credit_limit,
                "owes": balance,
                "points": customer.points,
            }
        )
    rows.sort(key=lambda row: -row["owes"])
    return Sheet(
        [
            Column("name", _("Customer")),
            Column("phone", _("Phone")),
            Column("limit", _("May owe up to"), MONEY),
            Column("owes", _("Owes"), MONEY),
            Column("points", _("Points"), NUMBER),
        ],
        rows,
        add_up(rows, "owes", "points"),
        _bars(_("Owes"), rows, "name", "owes"),
        note=_("Below nought, the shop owes them."),
    )


@report(
    "shop_suppliers",
    _("What the shop owes suppliers"),
    PHARMACY,
    PHARMACY_PERM,
    about=_("Their bills not yet paid, and how much of it is late."),
    has_period=False,
)
def shop_suppliers(f):
    today = timezone.localdate()
    rows = []
    for supplier in Supplier.objects.prefetch_related("invoices__payments", "invoices__returns").order_by(
        "name"
    ):
        owed = late = ZERO
        bills = 0
        for invoice in supplier.invoices.all():
            balance = invoice.balance
            if balance <= 0:
                continue
            bills += 1
            owed += balance
            if invoice.due_on < today:
                late += balance
        if bills:
            rows.append(
                {"name": supplier.name, "phone": supplier.phone, "bills": bills, "owed": owed, "late": late}
            )
    rows.sort(key=lambda row: -row["owed"])
    return Sheet(
        [
            Column("name", _("Supplier")),
            Column("phone", _("Phone")),
            Column("bills", _("Bills unpaid"), NUMBER),
            Column("owed", _("Owed"), MONEY),
            Column("late", _("Of which late"), MONEY),
        ],
        rows,
        add_up(rows, "bills", "owed", "late"),
        _bars(_("Owed"), rows, "name", "owed"),
    )


@report(
    "shop_bought",
    _("What came in from suppliers"),
    PHARMACY,
    PHARMACY_PERM,
    about=_("Deliveries received, supplier by supplier."),
)
def shop_bought(f):
    lines = GoodsReceiptLine.objects.filter(
        **f.within("receipt__received_at"), **f.here("receipt__store__branch")
    ).values("receipt__supplier__name", "receipt_id", "packs", "free_packs", "pack_size", "pack_cost")
    found = {}
    for line in lines:
        row = found.setdefault(
            line["receipt__supplier__name"],
            {"name": line["receipt__supplier__name"], "deliveries": set(), "units": 0, "cost": ZERO},
        )
        row["deliveries"].add(line["receipt_id"])
        row["units"] += (line["packs"] + line["free_packs"]) * line["pack_size"]
        row["cost"] += line["packs"] * line["pack_cost"]
    rows = []
    for row in sorted(found.values(), key=lambda row: -row["cost"]):
        rows.append({**row, "deliveries": len(row["deliveries"]), "cost": money(row["cost"])})
    return Sheet(
        [
            Column("name", _("Supplier")),
            Column("deliveries", _("Deliveries"), NUMBER),
            Column("units", _("Units"), NUMBER),
            Column("cost", _("What it cost"), MONEY),
        ],
        rows,
        add_up(rows, "deliveries", "units", "cost"),
        _bars(_("What it cost"), rows, "name", "cost"),
    )


@report(
    "shop_stock_kinds",
    _("Stock by kind of medicine"),
    PHARMACY,
    PHARMACY_PERM,
    about=_("What is on the shelves, by category, at cost and at its price."),
    has_period=False,
)
def shop_stock_kinds(f):
    found = {}
    levels = (
        StockLevel.objects.usable()
        .filter(store__in=stores_here(f.branch))
        .values("quantity", "batch__unit_cost", "batch__sale_price", "batch__medicine__category__name")
    )
    for level in levels:
        name = level["batch__medicine__category__name"] or str(_("No category"))
        row = found.setdefault(name, {"kind": name, "units": 0, "cost": ZERO, "price": ZERO})
        row["units"] += level["quantity"]
        row["cost"] += level["quantity"] * level["batch__unit_cost"]
        row["price"] += level["quantity"] * level["batch__sale_price"]
    rows = []
    for row in sorted(found.values(), key=lambda row: -row["cost"]):
        row = {**row, "cost": money(row["cost"]), "price": money(row["price"])}
        row["margin"] = percent(row["price"] - row["cost"], row["price"])
        rows.append(row)
    return Sheet(
        [
            Column("kind", _("Category")),
            Column("units", _("Units"), NUMBER),
            Column("cost", _("What it cost"), MONEY),
            Column("price", _("What it sells for"), MONEY),
            Column("margin", _("Margin (%)"), PERCENT),
        ],
        rows,
        add_up(rows, "units", "cost", "price"),
        _bars(_("What it cost"), rows, "kind", "cost"),
        note=_("Only what can still be sold: expired stock is in the expiry report."),
    )
