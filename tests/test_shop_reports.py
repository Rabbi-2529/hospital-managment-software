"""MediPOS M6: the reports a medicine shop reads, worked out from real sales."""

from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

import pytest

from apps.core.tenancy import tenant_context
from apps.pharmacy import buying, customers
from apps.pharmacy.models import Customer

from .test_ipd import doctor, make_patient, patient, wards  # noqa: F401
from .test_pharmacy import shop  # noqa: F401
from .test_reports import run
from .test_till import counter, pay, ring  # noqa: F401

pytestmark = pytest.mark.django_db
D = Decimal


@pytest.fixture
def day_of_sales(counter):  # noqa: F811
    """A strip of Napa for cash, ten Ace part by bKash, and a customer who leaves 5 owing."""
    with tenant_context(counter.tenant):
        counter.customer = Customer.objects.create(tenant=counter.tenant, name="Rahim", credit_limit=100)
    ring(counter, [{"medicine": counter.napa.pk, "count": 1, "sold_as": "strip"}], [pay(counter.cash, 20)])
    ring(
        counter,
        [{"medicine": counter.ace.pk, "count": 10}],
        [pay(counter.cash, 4), pay(counter.bkash, 6, "TX1")],
    )
    ring(
        counter,
        [{"medicine": counter.ace.pk, "count": 10}],
        [pay(counter.cash, 5)],
        customer=counter.customer.pk,
        due="5",
    )
    return counter


def sheet(shop_, key):
    with tenant_context(shop_.tenant):
        return run(key)


def test_the_shop_day_by_day(day_of_sales):
    today = sheet(day_of_sales, "shop_days")
    assert today.total["bills"] == 3 and today.total["total"] == D("40.00")
    assert today.total["due"] == D("5.00")
    # Every unit cost the shop 1.20, whatever it sold for: 30 units.
    assert today.total["cost"] == D("36.00") and today.total["profit"] == D("4.00")


def test_how_customers_paid(day_of_sales):
    with tenant_context(day_of_sales.tenant):
        customers.collect(
            day_of_sales.customer,
            amount=D("2"),
            mode=day_of_sales.cash,
            store=day_of_sales.main,
            actor=day_of_sales.user,
        )
    ways = {row["way"]: row["amount"] for row in sheet(day_of_sales, "shop_payments").rows}
    assert ways["Cash"] == D("29.00") and ways["bKash"] == D("6.00") and ways["Left on account"] == D("5.00")
    assert dict(sheet(day_of_sales, "shop_payments").headlines)["Dues collected"] == D("2.00")


def test_profit_on_each_bill_and_by_who_sold(day_of_sales):
    bills = sheet(day_of_sales, "shop_bills")
    assert len(bills.rows) == 3 and bills.total["total"] == D("40.00")
    assert all(row["profit"] == row["total"] - row["cost"] for row in bills.rows)
    staff = sheet(day_of_sales, "shop_staff").rows
    assert staff == [
        {
            "name": day_of_sales.user.full_name,
            "bills": 3,
            "total": D("40.00"),
            "discount": D("0.00"),
            "average": D("13.33"),
        }
    ]


def test_registers_customers_and_stock(day_of_sales):
    registers = sheet(day_of_sales, "shop_registers").rows
    assert registers[0]["number"] == day_of_sales.shift.number and registers[0]["sold"] == D("40.00")
    assert registers[0]["difference"] is None  # still open
    owing = sheet(day_of_sales, "shop_customers").rows
    assert owing == [{"name": "Rahim", "phone": "", "limit": D("100.00"), "owes": D("5.00"), "points": 0}]
    kinds = sheet(day_of_sales, "shop_stock_kinds")
    assert kinds.total["units"] == 230 - 10 + 50 - 20


def test_what_came_in_and_what_the_shop_owes(counter):  # noqa: F811
    with tenant_context(counter.tenant):
        invoice = buying.enter_invoice(
            supplier=counter.supplier,
            invoice_no="S-1",
            invoice_date=timezone.localdate() - timedelta(days=30),
            amount=D("240"),
            due_on=timezone.localdate() - timedelta(days=1),
        )
    owed = sheet(counter, "shop_suppliers").rows
    assert (
        owed[0]["owed"] == D("240.00")
        and owed[0]["late"] == D("240.00")
        and invoice.supplier == counter.supplier
    )
    assert sheet(counter, "shop_bought").rows == []  # what was on the shelves came in as opening stock
