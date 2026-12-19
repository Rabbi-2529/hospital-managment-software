"""MediPOS M5: the till without internet.

The till keeps a copy of the shelves and a queue of what it sold, and sends the queue when
the line is back. A sale sent twice is one sale; a refused one does not stop the rest.
"""

import json
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

import pytest

from apps.billing import cash
from apps.core.tenancy import tenant_context
from apps.pharmacy import customers, till
from apps.pharmacy.models import Customer, Sale, StockLevel

from .test_ipd import doctor, make_patient, patient, signed_in_as, wards  # noqa: F401
from .test_pharmacy import shop  # noqa: F401
from .test_till import counter, pay, ring  # noqa: F401

pytestmark = pytest.mark.django_db
D = Decimal


def kept(shop_, ref, count=2, when=None, **sale):
    """One sale as the till keeps it: Ace at 1.00 a piece, paid in cash."""
    when = timezone.now() - timedelta(hours=1) if when is None else when
    return {
        "ref": ref,
        "sold_at": when.isoformat() if hasattr(when, "isoformat") else when,
        "sale": {
            "lines": [{"medicine": shop_.ace.pk, "count": count}],
            "payments": [pay(shop_.cash, count)],
            "expected_total": f"{count}.00",
            **sale,
        },
    }


def send(shop_, *rows):
    with tenant_context(shop_.tenant):
        return till.take_offline(shop_.main, list(rows), actor=shop_.user)


def ace_left(shop_):
    with tenant_context(shop_.tenant):
        return StockLevel.objects.filter(store=shop_.main, batch__medicine=shop_.ace).units()


def test_the_copy_holds_what_is_on_the_shelves(counter):  # noqa: F811
    with tenant_context(counter.tenant):
        copy = till.offline_copy(counter.main)
    by_name = {row["name"]: row for row in copy["medicines"]}
    napa = by_name["Napa 500 mg"]
    assert [b["no"] for b in napa["batches"]] == ["OLD", "NEW"] and napa["available"] == 230
    assert "8941100" in napa["codes"] and [p["unit"] for p in napa["packs"]] == ["piece", "strip", "box"]
    assert by_name["Ace 500 mg"]["available"] == 50 and copy["store"] == counter.main.pk


def test_a_sale_sent_twice_is_one_sale(counter):  # noqa: F811
    sold = timezone.now() - timedelta(hours=2)
    first = send(counter, kept(counter, "till-1", when=sold))[0]
    again = send(counter, kept(counter, "till-1", when=sold))[0]
    assert first["ok"] and not first["again"]
    assert again["ok"] and again["again"] and again["sale"] == first["sale"]
    assert ace_left(counter) == 48
    with tenant_context(counter.tenant):
        sale = Sale.objects.get(pk=first["sale"])
        assert sale.sold_offline and sale.shift == counter.shift
        assert abs(sale.sold_at - sold) < timedelta(seconds=1)  # when it was sold, not sent


def test_pressing_pay_twice_is_one_sale(counter):  # noqa: F811
    body = [{"medicine": counter.ace.pk, "count": 1}]
    one = ring(counter, body, [pay(counter.cash, 1)], ref="basket-9")
    two = ring(counter, body, [pay(counter.cash, 1)], ref="basket-9")
    assert one.pk == two.pk and ace_left(counter) == 49


@pytest.mark.parametrize(
    "when, said",
    [
        (timezone.now() + timedelta(hours=1), "clock"),
        (timezone.now() - timedelta(days=8), "clock"),
        ("2026-01-01T10:00:00", "no time"),
        ("", "no time"),
    ],
)
def test_a_sale_with_a_wrong_time_is_refused(counter, when, said):  # noqa: F811
    answer = send(counter, kept(counter, "till-t", when=when))[0]
    assert not answer["ok"] and said in answer["error"] and ace_left(counter) == 50


def test_one_refused_sale_does_not_stop_the_rest(counter):  # noqa: F811
    answers = send(counter, kept(counter, "a"), kept(counter, "b", count=500), kept(counter, "c"))
    assert [a["ok"] for a in answers] == [True, False, True]
    assert "Ace" in answers[1]["error"] and ace_left(counter) == 46


def test_what_needs_the_server_cannot_be_sold_without_it(counter):  # noqa: F811
    with tenant_context(counter.tenant):
        regular = Customer.objects.create(tenant=counter.tenant, name="Rahim", credit_limit=100)
    for extra in ({"customer": regular.pk}, {"due": "1.00"}, {"points": 3}):
        answer = send(counter, kept(counter, "x", **extra))[0]
        assert not answer["ok"] and "account or points" in answer["error"]
    # What the till sends for nothing at all is not a customer.
    assert send(counter, kept(counter, "y", customer=None, due="0.00", points=0))[0]["ok"]


def test_a_price_that_moved_waits_for_somebody(counter):  # noqa: F811
    answer = send(counter, kept(counter, "p", expected_total="1.50"))[0]
    assert not answer["ok"] and "The total is now" in answer["error"]


def test_no_open_register_no_sending(counter):  # noqa: F811
    with tenant_context(counter.tenant):
        cash.close_shift(counter.shift, counted=500)
    answer = send(counter, kept(counter, "r"))[0]
    assert not answer["ok"] and "Open the register" in answer["error"]


def test_a_sale_without_its_number_is_refused(counter):  # noqa: F811
    assert not send(counter, {"sale": {}})[0]["ok"]
    assert send(counter, "nonsense")[0]["error"]
    with tenant_context(counter.tenant):
        assert till.take_offline(counter.main, "nonsense", actor=counter.user) == []


def test_the_screens(client, counter):  # noqa: F811
    client.force_login(counter.user)
    page = client.get("/pharmacy/till/").content.decode()
    assert "till_offline.js" in page and "pos-queue-dialog" in page and "pos-offline" in page

    copy = client.get("/pharmacy/till/copy/").json()
    assert {row["name"] for row in copy["medicines"]} == {"Napa 500 mg", "Ace 500 mg"}

    body = {"sales": [kept(counter, "screen-1")]}
    sent = client.post("/pharmacy/till/sync/", json.dumps(body), content_type="application/json").json()
    assert sent["results"][0]["ok"] and sent["results"][0]["number"].startswith("PS-")

    worker = client.get("/pharmacy/till/worker.js")
    assert worker.status_code == 200 and worker["Content-Type"].startswith("application/javascript")
    assert worker["Service-Worker-Allowed"] == "/pharmacy/till/" and "no-cache" in worker["Cache-Control"]
    assert 'const TILL = "/pharmacy/till/"' in worker.content.decode()

    register = client.get("/pharmacy/register/").content.decode()
    assert "data-till-waiting" in register and "till_offline.js" in register


def test_the_till_needs_a_seller(counter, signed_in_as):  # noqa: F811
    client = signed_in_as("Lab Technician")
    assert client.get("/pharmacy/till/copy/").status_code == 403
    assert client.post("/pharmacy/till/sync/", "{}", content_type="application/json").status_code == 403


def test_what_a_customer_owed_before_counts(counter):  # noqa: F811
    with tenant_context(counter.tenant):
        brought = Customer.objects.create(
            tenant=counter.tenant, name="Karim", credit_limit=500, opening_due=D("120.50")
        )
        assert brought.balance == D("120.50") and brought.room == D("379.50")
        first = customers.ledger(brought)[0]
        assert first["owed"] == D("120.50") and first["balance"] == D("120.50")
        credit = Customer.objects.create(tenant=counter.tenant, name="Rina", opening_due=D("-30"))
        assert credit.balance == D("-30.00") and customers.ledger(credit)[0]["paid"] == D("30")
