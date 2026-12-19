"""What the books say: balances, and the reports an accountant reads.

The reports go in the report centre with the rest, so they print and download the same way.
The books are kept for the whole business, so a branch chosen there does not narrow them.
"""

from datetime import timedelta
from decimal import Decimal

from django.db.models import F, Sum
from django.utils.translation import gettext_lazy as _

from apps.core.numbered import money
from apps.reports.kit import BOOKS, MONEY, Column, Sheet, add_up, report
from apps.reports.library import _bars

from .models import Account, AccountType, JournalLine

ZERO = Decimal(0)
PERM = "accounting.report_account"
WHOLE = _("The books are kept for the whole business: a branch chosen here does not narrow them.")


def totals(*, since=None, until=None, accounts=None):
    """{account id: (debits, credits)} over the dates given, either end left open."""
    lines = JournalLine.objects.all()
    if since is not None:
        lines = lines.filter(entry__date__gte=since)
    if until is not None:
        lines = lines.filter(entry__date__lte=until)
    if accounts is not None:
        lines = lines.filter(account__in=accounts)
    rows = lines.values("account").annotate(d=Sum("debit"), c=Sum("credit"))
    # Quantized because SQLite adds decimals up as floats.
    return {row["account"]: (money(row["d"]), money(row["c"])) for row in rows}


def balance(account, debit, credit):
    """On the side the account grows on: what an asset holds, what a liability owes."""
    return debit - credit if account.debit_normal else credit - debit


def balances(*, since=None, until=None, types=None):
    """[(account, balance)] in code order, leaving out what never moved."""
    found = totals(since=since, until=until)
    accounts = Account.objects.select_related("mode").order_by("code")
    if types:
        accounts = accounts.filter(type__in=types)
    return [(a, balance(a, *found[a.pk])) for a in accounts if a.pk in found]


def money_held(until=None):
    """[(account, balance)] of each cash drawer, bank and wallet."""
    found = totals(until=until)
    accounts = Account.objects.filter(mode__isnull=False).select_related("mode").order_by("code")
    return [(a, balance(a, *found.get(a.pk, (ZERO, ZERO)))) for a in accounts]


def profit(since, until):
    """(income, expenses, profit) over the period."""
    income = sum((b for _a, b in balances(since=since, until=until, types=[AccountType.INCOME])), ZERO)
    spent = sum((b for _a, b in balances(since=since, until=until, types=[AccountType.EXPENSE])), ZERO)
    return income, spent, income - spent


def statement(account, since, until):
    """(opening balance, [rows], closing balance) of one account, each row with its running balance."""
    before = totals(until=since - timedelta(days=1), accounts=[account])
    opening = balance(account, *before.get(account.pk, (ZERO, ZERO)))
    lines = (
        JournalLine.objects.filter(account=account, entry__date__gte=since, entry__date__lte=until)
        .select_related("entry")
        .order_by("entry__date", "entry__pk", "pk")
    )
    running, rows = opening, []
    for line in lines:
        running += balance(account, line.debit, line.credit)
        rows.append({"line": line, "entry": line.entry, "balance": running})
    return opening, rows, running


# ------------------------------------------------------------------------ reports


def _row(account, value, **extra):
    return {"code": account.code, "account": account.label, "amount": value, **extra}


@report(
    "books_trial",
    _("Trial balance"),
    BOOKS,
    PERM,
    about=_("Every account's balance on the last day chosen. Debits and credits come out the same."),
)
def trial_balance(f):
    found = totals(until=f.period.end)
    rows = []
    for account in Account.objects.select_related("mode").order_by("code"):
        if account.pk not in found:
            continue
        debit, credit = found[account.pk]
        net = debit - credit
        if net:
            rows.append(
                {
                    "code": account.code,
                    "account": account.label,
                    "type": account.get_type_display(),
                    "debit": max(net, ZERO),
                    "credit": max(-net, ZERO),
                }
            )
    return Sheet(
        [
            Column("code", _("Code")),
            Column("account", _("Account")),
            Column("type", _("Type")),
            Column("debit", _("Debit"), MONEY),
            Column("credit", _("Credit"), MONEY),
        ],
        rows,
        add_up(rows, "debit", "credit"),
        note=WHOLE,
    )


@report(
    "books_profit",
    _("Profit and loss"),
    BOOKS,
    PERM,
    about=_("What came in and what it cost to run, over the dates chosen."),
)
def profit_and_loss(f):
    rows = []
    income = balances(since=f.period.start, until=f.period.end, types=[AccountType.INCOME])
    spent = balances(since=f.period.start, until=f.period.end, types=[AccountType.EXPENSE])
    for account, value in income:
        rows.append(_row(account, value, side=str(_("Income"))))
    for account, value in spent:
        rows.append(_row(account, -value, side=str(_("Expense"))))
    made = sum((v for _a, v in income), ZERO)
    cost = sum((v for _a, v in spent), ZERO)
    return Sheet(
        [
            Column("side", _("Side")),
            Column("code", _("Code")),
            Column("account", _("Account")),
            Column("amount", _("Amount"), MONEY),
        ],
        rows,
        {"amount": made - cost},
        _bars(_("Spent"), [_row(a, v) for a, v in spent], "account", "amount"),
        note=_("Expenses are shown less than nought. The total is the profit, or the loss.")
        + " "
        + str(WHOLE),
        headlines=[
            (_("Income"), made),
            (_("Expenses"), cost),
            (_("Profit") if made >= cost else _("Loss"), made - cost),
        ],
    )


@report(
    "books_position",
    _("Balance sheet"),
    BOOKS,
    PERM,
    about=_("What the business holds, what it owes and what is the owner's, on the last day chosen."),
)
def balance_sheet(f):
    every = {a.pk: (a, v) for a, v in balances(until=f.period.end)}
    rows, sums = [], {}
    for kind, side in (
        (AccountType.ASSET, _("Holds")),
        (AccountType.LIABILITY, _("Owes")),
        (AccountType.EQUITY, _("Owner's")),
    ):
        mine = [(a, v) for a, v in every.values() if a.type == kind and v]
        rows += [_row(a, v, side=str(side)) for a, v in mine]
        sums[kind] = sum((v for _a, v in mine), ZERO)
    _income, _spent, earned = profit(None, f.period.end)
    rows.append(
        {"side": str(_("Owner's")), "code": "", "account": str(_("Profit kept, to date")), "amount": earned}
    )
    owed = sums[AccountType.LIABILITY] + sums[AccountType.EQUITY] + earned
    return Sheet(
        [
            Column("side", _("Side")),
            Column("code", _("Code")),
            Column("account", _("Account")),
            Column("amount", _("Amount"), MONEY),
        ],
        rows,
        note=_("What it holds comes out the same as what it owes and the owner's together.")
        + " "
        + str(WHOLE),
        headlines=[(_("Holds"), sums[AccountType.ASSET]), (_("Owes and the owner's"), owed)],
    )


@report(
    "books_money",
    _("Cash and bank"),
    BOOKS,
    PERM,
    about=_(
        "Each drawer, bank account and wallet: what it held, what came in and went out, and what it holds."
    ),
)
def cash_and_bank(f):
    before = totals(until=f.period.start - timedelta(days=1))
    during = totals(since=f.period.start, until=f.period.end)
    rows = []
    for account in Account.objects.filter(mode__isnull=False).select_related("mode").order_by("code"):
        opening = balance(account, *before.get(account.pk, (ZERO, ZERO)))
        came, went = during.get(account.pk, (ZERO, ZERO))
        if opening or came or went:
            rows.append(
                {
                    "account": account.label,
                    "opening": opening,
                    "in": came,
                    "out": went,
                    "closing": opening + came - went,
                }
            )
    return Sheet(
        [
            Column("account", _("Account")),
            Column("opening", _("At the start"), MONEY),
            Column("in", _("In"), MONEY),
            Column("out", _("Out"), MONEY),
            Column("closing", _("At the end"), MONEY),
        ],
        rows,
        add_up(rows, "opening", "in", "out", "closing"),
        _bars(_("At the end"), rows, "account", "closing"),
        note=WHOLE,
    )


@report(
    "books_spent",
    _("Where the money went"),
    BOOKS,
    PERM,
    about=_("Every expense heading over the dates chosen, salaries and stock used among them."),
)
def where_it_went(f):
    spent = balances(since=f.period.start, until=f.period.end, types=[AccountType.EXPENSE])
    rows = [_row(a, v) for a, v in spent if v]
    return Sheet(
        [Column("code", _("Code")), Column("account", _("Heading")), Column("amount", _("Spent"), MONEY)],
        rows,
        add_up(rows, "amount"),
        _bars(_("Spent"), rows, "account", "amount"),
        note=WHOLE,
    )


def unbalanced_entries():
    """Entries whose lines do not come out the same. Never any, unless something is wrong."""
    from .models import JournalEntry

    return JournalEntry.objects.annotate(d=Sum("lines__debit"), c=Sum("lines__credit")).exclude(d=F("c"))
