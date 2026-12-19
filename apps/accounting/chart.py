"""The chart of accounts every business starts with.

The accounts the books post to by themselves carry a key, and their names are shown in the
reader's language. The everyday expense and income headings are ordinary accounts, written
in the business's own language when the chart is made, so they can be renamed like any other.
"""

from django.utils import translation
from django.utils.translation import gettext
from django.utils.translation import gettext_noop as N_

from apps.masters.models import PaymentKind, PaymentMode

from .models import Account, AccountType

A, L, E, IN, X = (
    AccountType.ASSET,
    AccountType.LIABILITY,
    AccountType.EQUITY,
    AccountType.INCOME,
    AccountType.EXPENSE,
)

SYSTEM_ACCOUNTS = {
    # key: (code, name, type)
    "patients_owe": ("1200", N_("Patients owe us"), A),
    "insurers_owe": ("1210", N_("Insurers owe us"), A),
    "customers_owe": ("1220", N_("Shop customers owe us"), A),
    "medicine_stock": ("1300", N_("Medicines in stock"), A),
    "supplies_stock": ("1310", N_("Supplies in the storeroom"), A),
    "staff_loans": ("1400", N_("Staff loans and advances"), A),
    "suppliers_owed": ("2100", N_("We owe medicine suppliers"), L),
    "not_billed": ("2110", N_("Delivered, the supplier's bill to come"), L),
    "stores_owed": ("2120", N_("We owe storeroom suppliers"), L),
    "tax": ("2200", N_("VAT and tax to pay"), L),
    "deposits": ("2300", N_("Patients' deposits held"), L),
    "deductions": ("2400", N_("Held back from salaries"), L),
    "capital": ("3000", N_("Owner's capital"), E),
    "opening": ("3100", N_("Opening balances"), E),
    "drawings": ("3200", N_("Owner's drawings"), E),
    "services": ("4000", N_("Hospital services"), IN),
    "medicines": ("4010", N_("Medicines sold"), IN),
    "credit_notes": ("4020", N_("Taken off bills"), IN),
    "shop_returns": ("4030", N_("Medicines brought back"), IN),
    "points": ("4040", N_("Paid with points"), IN),
    "other_income": ("4900", N_("Other income"), IN),
    "cogs": ("5000", N_("What the medicines sold cost"), X),
    "supplies_used": ("5010", N_("Supplies used"), X),
    "stock_loss": ("5100", N_("Stock lost, out of date or counted short"), X),
    "salaries": ("5200", N_("Salaries"), X),
    "commission": ("5300", N_("Doctors' commission"), X),
    "bad_debts": ("5400", N_("Written off: nobody will pay"), X),
}

DEFAULT_EXPENSES = [
    ("6000", N_("Rent")),
    ("6010", N_("Electricity, water and gas")),
    ("6020", N_("Internet and phone")),
    ("6030", N_("Repairs and maintenance")),
    ("6040", N_("Cleaning and laundry")),
    ("6050", N_("Transport")),
    ("6060", N_("Bank and mobile banking charges")),
    ("6070", N_("Licences and fees")),
    ("6080", N_("Food")),
    ("6900", N_("Other expenses")),
]
DEFAULT_INCOME = [("4910", N_("Rent received")), ("4920", N_("Donations and grants"))]

#: Where new headings get their codes: expenses 6000-8999, other income 4910-4999.
HEADING_CODES = {X: ("6000", "8999"), IN: ("4910", "4999")}
#: Keys a person may also choose on an expense: paying what the storeroom owes. Medicine
#: suppliers are paid against their bills in the pharmacy, which keeps what each is owed.
PAYABLE_BY_HAND = ("stores_owed",)


def system_label(key):
    return gettext(SYSTEM_ACCOUNTS[key][1]) if key in SYSTEM_ACCOUNTS else None


def system_account(key):
    """The business's account `key`, made the first time it is needed."""
    code, name, kind = SYSTEM_ACCOUNTS[key]
    account = Account.objects.filter(system_key=key).first()
    if account is None:
        account = Account.objects.create(system_key=key, code=_free_code(code), name=name, type=kind)
    return account


def money_account(mode):
    """The account behind a way of being paid: the cash drawer, a card machine, bKash, a bank."""
    if mode is None or mode.kind == PaymentKind.CREDIT:
        # "On credit" is a promise, not money: what it stands for is owed, and owed is posted so.
        raise ValueError("A way of paying on credit holds no money.")
    account = Account.objects.filter(mode=mode).first()
    if account is None:
        account = Account.objects.create(mode=mode, code=_free_code("1100"), name=mode.name, type=A)
    return account


def cash_mode():
    return PaymentMode.objects.filter(kind=PaymentKind.CASH).order_by("-is_active", "pk").first()


def headings(kind):
    """Expense or income headings people choose from: theirs, not the ones the books fill."""
    return Account.objects.filter(type=kind, system_key="", mode__isnull=True)


def next_heading_code(kind):
    low, high = HEADING_CODES[kind]
    codes = [
        int(code)
        for code in Account.objects.filter(code__gte=low, code__lte=high).values_list("code", flat=True)
        if code.isdigit()
    ]
    return _free_code(str(max(codes) // 10 * 10 + 10 if codes else int(low)))


def _free_code(start):
    code, taken = int(start), set(Account.objects.values_list("code", flat=True))
    while str(code) in taken:
        code += 1
    return str(code)


def ensure_chart(language=None):
    """Make whatever is missing of the starting chart. Safe to run again."""
    for key in SYSTEM_ACCOUNTS:
        system_account(key)
    for mode in PaymentMode.objects.exclude(kind=PaymentKind.CREDIT):
        money_account(mode)
    if not headings(X).exists() and not headings(IN).exists():
        with translation.override(language or translation.get_language()):
            for code, name in DEFAULT_EXPENSES:
                Account.objects.create(code=_free_code(code), name=gettext(name), type=X)
            for code, name in DEFAULT_INCOME:
                Account.objects.create(code=_free_code(code), name=gettext(name), type=IN)
