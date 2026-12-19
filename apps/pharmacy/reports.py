"""The day book, the margin report and the controlled drugs register."""

from collections import defaultdict
from decimal import Decimal

from django.db.models import Sum

from apps.masters.models import PaymentKind

from .models import (
    CustomerPayment,
    GoodsReceipt,
    Sale,
    SaleLine,
    SalePayment,
    SaleReturn,
    SaleReturnLine,
    StockMove,
    money,
)


def money_by_mode(sales):
    """[{mode, kind, amount}]: what `sales` brought in, by the way it was paid.

    A sale paid in parts (cash and bKash) counts each part under its own way. One paid
    the old way, at a single go, counts its total under the one way it names.
    """
    split = (
        SalePayment.objects.filter(sale__in=sales)
        .values("mode__name", "mode__kind")
        .annotate(n=Sum("amount"))
    )
    # A sale left wholly on a customer's account, or paid wholly in points, took no money.
    whole = (
        sales.filter(payments__isnull=True, mode__isnull=False)
        .values("mode__name", "mode__kind")
        .annotate(n=Sum("total"))
    )
    found = defaultdict(Decimal)
    for row in [*split, *whole]:
        found[(row["mode__name"], row["mode__kind"])] += row["n"] or 0
    return [{"mode": name, "kind": kind, "amount": money(n)} for (name, kind), n in found.items()]


def day_book(store, day):
    """What the drawer should hold at the end of `day`, and where the rest went."""
    sales = Sale.objects.filter(store=store, sold_at__date=day)
    returns = SaleReturn.objects.filter(sale__store=store, returned_at__date=day)
    counter = sales.filter(admission__isnull=True)
    account = counter.filter(mode__kind=PaymentKind.CREDIT)
    paid = counter.exclude(mode__kind=PaymentKind.CREDIT)
    modes = defaultdict(lambda: {"taken": Decimal(0), "refunded": Decimal(0)})
    for row in money_by_mode(paid.filter(total__gt=0)):
        if row["kind"] != PaymentKind.CREDIT:
            modes[row["mode"] or "--"]["taken"] += row["amount"]
    # Dues customers brought in are money taken today, whenever they bought.
    dues = CustomerPayment.objects.filter(store=store, received_at__date=day)
    for row in dues.values("mode__name").annotate(n=Sum("amount")):
        modes[row["mode__name"]]["taken"] += money(row["n"])
    for row in (
        returns.filter(sale__admission__isnull=True, refund__gt=0)
        .exclude(sale__mode__kind=PaymentKind.CREDIT)
        .values("mode__name")
        .annotate(n=Sum("refund"))
    ):
        modes[row["mode__name"] or "--"]["refunded"] = money(row["n"])
    rows = [
        {"mode": mode, **figures, "net": money(figures["taken"] - figures["refunded"])}
        for mode, figures in sorted(modes.items())
    ]

    def total(queryset, field):
        return money(queryset.aggregate(n=Sum(field))["n"])

    receipts = GoodsReceipt.objects.filter(store=store, received_at__date=day).prefetch_related("lines")
    return {
        "modes": rows,
        "taken": money(sum(row["taken"] for row in rows)),
        "refunded": money(sum(row["refunded"] for row in rows)),
        "net": money(sum(row["net"] for row in rows)),
        "sale_count": counter.count(),
        "discount": total(counter, "discount"),
        "on_account": total(account, "total"),
        "customer_due": total(counter, "due"),
        "points_paid": total(counter, "points_paid"),
        "dues_collected": total(dues, "amount"),
        "inpatient": total(sales.filter(admission__isnull=False), "total"),
        "inpatient_back": total(returns.filter(sale__admission__isnull=False), "refund"),
        "received": money(sum(receipt.total for receipt in receipts)),
        "sales": list(sales.select_related("patient", "mode", "sold_by").order_by("sold_at")),
        "returns": list(returns.select_related("sale__patient", "mode", "returned_by")),
    }


def margins(store, start, end):
    """For each medicine: sold, brought in, cost, and what was left.

    Income is after discount and refunds. The cost of something returned comes back only
    if it went back on the shelf; otherwise the hospital paid for it and has nothing.
    """
    rows = defaultdict(lambda: {"units": 0, "income": Decimal(0), "cost": Decimal(0)})
    names = {}
    lines = SaleLine.objects.filter(
        sale__store=store, sale__sold_at__date__gte=start, sale__sold_at__date__lte=end
    ).select_related("medicine", "sale")
    for line in lines:
        names[line.medicine_id] = line.medicine
        row = rows[line.medicine_id]
        share = line.sale.total / line.sale.subtotal if line.sale.subtotal else Decimal(0)
        row["units"] += line.quantity
        row["income"] += line.amount * share
        row["cost"] += line.unit_cost * line.quantity
    back = SaleReturnLine.objects.filter(
        sale_return__sale__store=store,
        sale_return__returned_at__date__gte=start,
        sale_return__returned_at__date__lte=end,
    ).select_related("line__medicine")
    for returned in back:
        line = returned.line
        names[line.medicine_id] = line.medicine
        row = rows[line.medicine_id]
        row["units"] -= returned.quantity
        row["income"] -= returned.amount
        if returned.restocked:
            row["cost"] -= line.unit_cost * returned.quantity

    table = []
    for key, row in rows.items():
        income, cost = money(row["income"]), money(row["cost"])
        table.append(
            {
                "medicine": names[key],
                "units": row["units"],
                "income": income,
                "cost": cost,
                "margin": income - cost,
                "percent": round((income - cost) / income * 100, 1) if income else None,
            }
        )
    table.sort(key=lambda row: row["margin"], reverse=True)
    totals = {key: sum((row[key] for row in table), Decimal(0)) for key in ("income", "cost", "margin")}
    return table, totals


def controlled_register(store, start, end):
    """Every movement of a controlled drug, oldest first, with who had it."""
    moves = list(
        StockMove.objects.filter(
            store=store,
            batch__medicine__is_controlled=True,
            moved_at__date__gte=start,
            moved_at__date__lte=end,
        )
        .select_related("batch__medicine", "moved_by")
        .order_by("batch__medicine__brand_name", "moved_at", "pk")
    )
    sales = {
        sale.number: sale
        for sale in Sale.objects.filter(
            store=store, number__in={move.reference for move in moves if move.reference}
        ).select_related("patient")
    }
    for move in moves:
        sale = sales.get(move.reference)
        move.given_to = sale.buyer if sale else ""
        move.prescriber = sale.prescribed_by if sale else ""
    return moves
