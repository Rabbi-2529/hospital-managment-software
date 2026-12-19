"""The full-screen till and its cash register (MediPOS's POS, on the hospital's own stock)."""

import json
from decimal import Decimal

import pytest

from apps.billing import cash
from apps.core.tenancy import tenant_context
from apps.masters.models import DiscountReason, PaymentMode
from apps.pharmacy import reports, till
from apps.pharmacy.models import HeldCart, Sale, StockLevel

from .test_ipd import doctor, make_patient, patient, wards  # noqa: F401
from .test_pharmacy import shop  # noqa: F401

pytestmark = pytest.mark.django_db
D = Decimal


@pytest.fixture
def counter(shop, admin_a):  # noqa: F811
    """A strip of ten and a box of a hundred Napa, two batches, and an open register."""
    with tenant_context(shop.tenant):
        shop.napa.strip_size, shop.napa.units_per_pack = 10, 100
        shop.napa.save()
        shop.old = shop.fill(shop.napa, 30, expires=60, price="2.00", batch_no="OLD")
        shop.new = shop.fill(shop.napa, 200, expires=400, price="2.50", batch_no="NEW")
        shop.fill(shop.ace, 50, price="1.00")
        shop.bkash = PaymentMode.objects.get(code="BKASH")
        shop.reason = DiscountReason.objects.filter(needs_approval=False).first()
        shop.shift = cash.open_shift(user=admin_a, branch=shop.branch, opening_cash=500)
    shop.user = admin_a
    return shop


def ring(till_shop, lines, payments, **extra):
    data = {"lines": lines, "payments": payments, **extra}
    with tenant_context(till_shop.tenant):
        return till.ring_up(till_shop.main, data, actor=till_shop.user)


def pay(mode, amount, reference=""):
    return {"mode": mode.pk, "amount": str(amount), "reference": reference}


def test_strips_come_off_the_first_to_expire_and_change_is_given(counter):
    sale = ring(
        counter, [{"medicine": counter.napa.pk, "count": 2, "sold_as": "strip"}], [pay(counter.cash, 50)]
    )
    with tenant_context(counter.tenant):
        lines = list(sale.lines.all())
        # 30 of the old batch, none of the new: 20 pieces.
        assert [(line.batch.batch_no, line.quantity, line.sold_as) for line in lines] == [
            ("OLD", 20, "strip")
        ]
        assert sale.total == D("40.00") and sale.tendered == D("50.00") and sale.change == D("10.00")
        assert lines[0].packs == "2 strips"
        assert sale.shift == counter.shift


def test_a_box_runs_across_two_batches(counter):
    sale = ring(
        counter, [{"medicine": counter.napa.pk, "count": 1, "sold_as": "box"}], [pay(counter.cash, 300)]
    )
    with tenant_context(counter.tenant):
        assert [(line.batch.batch_no, line.quantity) for line in sale.lines.all()] == [
            ("OLD", 30),
            ("NEW", 70),
        ]
        assert sale.total == D("60.00") + D("175.00")


def test_the_person_at_the_till_may_choose_the_batch(counter):
    line = {"medicine": counter.napa.pk, "count": 4, "batch": counter.new.pk}
    sale = ring(counter, [line], [pay(counter.cash, 10)])
    with tenant_context(counter.tenant):
        assert [line.batch.batch_no for line in sale.lines.all()] == ["NEW"]
        assert StockLevel.objects.get(batch=counter.old).quantity == 30


def test_line_and_sale_discounts_vat_and_rounding(counter):
    with tenant_context(counter.tenant):
        counter.main.vat_percent, counter.main.round_to = D("5"), D("1.00")
        counter.main.save()
    lines = [
        {"medicine": counter.napa.pk, "count": 7, "discount_percent": "10"},  # 14.00 less 1.40
        {"medicine": counter.ace.pk, "count": 3},  # 3.00
    ]
    sale = ring(
        counter,
        lines,
        [pay(counter.cash, 20)],
        discount="0.60",
        discount_reason=counter.reason.pk,
        expected_total="16.00",
    )
    # 15.60 - 0.60 = 15.00, VAT 0.75 = 15.75, rounded to 16.00.
    assert (sale.subtotal, sale.discount, sale.vat, sale.rounding, sale.total) == (
        D("15.60"),
        D("0.60"),
        D("0.75"),
        D("0.25"),
        D("16.00"),
    )


def test_a_discount_needs_a_reason_even_on_one_line(counter):
    with pytest.raises(Exception, match="why there is a discount"):
        ring(
            counter,
            [{"medicine": counter.ace.pk, "count": 2, "discount_percent": "50"}],
            [pay(counter.cash, 5)],
        )


def test_paying_part_cash_part_bkash(counter):
    sale = ring(
        counter,
        [{"medicine": counter.ace.pk, "count": 30}],
        [pay(counter.cash, 20), pay(counter.bkash, 15, "TX1")],
    )
    with tenant_context(counter.tenant):
        parts = [(part.mode.name, part.amount, part.reference) for part in sale.payments.all()]
        assert parts == [("Cash", D("15.00"), ""), ("bKash", D("15.00"), "TX1")]
        assert sale.change == D("5.00")
        figures = cash.shift_figures(counter.shift)
        assert {row["mode"]: row["taken"] for row in figures["rows"]} == {
            "Cash": D("15.00"),
            "bKash": D("15.00"),
        }
        assert figures["expected"] == D("515.00")
        book = reports.day_book(counter.main, sale.sold_at.date())
        assert {row["mode"]: row["taken"] for row in book["modes"]} == {
            "Cash": D("15.00"),
            "bKash": D("15.00"),
        }


@pytest.mark.parametrize(
    "payments, said",
    [
        (lambda s: [pay(s.bkash, 40, "TX")], "more than the bill"),
        (lambda s: [pay(s.bkash, 10, "TX")], "still to pay"),
        (lambda s: [pay(s.bkash, 30)], "transaction number"),
        (lambda s: [pay(s.cash, 10)], "owe"),
        (lambda s: [pay(s.bkash, 30, "TX"), pay(s.cash, 5)], "Nothing is left for cash"),
    ],
)
def test_payments_that_do_not_add_up_are_refused(counter, payments, said):
    with pytest.raises(Exception, match=said):
        ring(counter, [{"medicine": counter.ace.pk, "count": 30}], payments(counter))


def test_no_register_no_sale(counter):
    with tenant_context(counter.tenant):
        cash.close_shift(counter.shift, counted=500)
    with pytest.raises(Exception, match="Open the register"):
        ring(counter, [{"medicine": counter.ace.pk, "count": 1}], [pay(counter.cash, 1)])


def test_a_price_that_moved_is_not_charged_silently(counter):
    with pytest.raises(Exception, match="The total is now"):
        ring(
            counter, [{"medicine": counter.ace.pk, "count": 2}], [pay(counter.cash, 5)], expected_total="1.00"
        )


def test_not_sold_by_the_strip_is_refused(counter):
    with pytest.raises(Exception, match="not sold that way"):
        ring(counter, [{"medicine": counter.ace.pk, "count": 1, "sold_as": "strip"}], [pay(counter.cash, 10)])


def test_search_scan_and_best_sellers(counter):
    with tenant_context(counter.tenant):
        found = till.search(counter.main, "8941100")
        assert [row["name"] for row in found] == ["Napa 500 mg"]
        napa = found[0]
        assert [p["unit"] for p in napa["packs"]] == ["piece", "strip", "box"]
        assert [b["no"] for b in napa["batches"]] == ["OLD", "NEW"] and napa["available"] == 230
        assert till.search(counter.main, counter.ace.scan_code)[0]["name"] == "Ace 500 mg"
        assert {row["name"] for row in till.best_sellers(counter.main)} == {"Napa 500 mg", "Ace 500 mg"}


def test_put_aside_and_taken_back(counter):
    lines = [{"medicine": counter.napa.pk, "count": 1, "sold_as": "strip"}]
    with tenant_context(counter.tenant):
        cart = till.hold(counter.main, {"label": "Mr Karim", "lines": lines}, actor=counter.user)
        back = till.recall(cart, counter.main)
        assert back[0]["sold_as"] == "strip" and back[0]["item"]["name"] == "Napa 500 mg"
        assert not HeldCart.objects.exists()


# ------------------------------------------------------------------- the screens


def test_the_till_end_to_end(client, counter):
    client.force_login(counter.user)
    page = client.get("/pharmacy/till/")
    assert page.status_code == 200 and b"pos-pay" in page.content
    found = client.get("/pharmacy/till/search/", {"q": "napa"}).json()["results"]
    assert found[0]["name"] == "Napa 500 mg"

    body = {
        "lines": [{"medicine": counter.napa.pk, "count": 1, "sold_as": "strip"}],
        "payments": [pay(counter.cash, 100)],
        "expected_total": "20.00",
    }
    sold = client.post("/pharmacy/till/sell/", json.dumps(body), content_type="application/json").json()
    assert sold["change"] == "80.00"
    for size in ("58", "80", "a4"):
        slip = client.get(f"/pharmacy/sales/{sold['sale']}/print/", {"size": size}).content.decode()
        assert sold["number"] in slip and "1 strip" in slip

    refused = client.post(
        "/pharmacy/till/sell/", json.dumps({**body, "lines": []}), content_type="application/json"
    )
    assert refused.status_code == 400 and "at least one" in refused.json()["error"]

    held = client.post("/pharmacy/till/hold/", json.dumps(body), content_type="application/json").json()[
        "held"
    ]
    assert client.get("/pharmacy/till/held/").json()["held"][0]["id"] == held
    assert client.post("/pharmacy/till/held/", {"cart": held}).json()["lines"][0]["count"] == 1


def test_open_and_close_the_register_with_its_z_report(client, counter):
    client.force_login(counter.user)
    with tenant_context(counter.tenant):
        cash.close_shift(counter.shift, counted=500)
    assert b"Open the register" in client.get("/pharmacy/register/").content
    assert client.post("/pharmacy/register/", {"action": "open", "opening_cash": "200"}).status_code == 302
    body = {"lines": [{"medicine": counter.ace.pk, "count": 5}], "payments": [pay(counter.cash, 5)]}
    client.post("/pharmacy/till/sell/", json.dumps(body), content_type="application/json")
    page = client.get("/pharmacy/register/").content.decode()
    assert "205.00" in page  # what the drawer should hold

    closed = client.post("/pharmacy/register/", {"action": "close", "counted": "205"})
    report = client.get(closed["Location"]).content.decode()
    assert "Z report" in report and "205.00" in report


def test_a_shop_rings_up_without_billing_pages(client, counter):
    from apps.subscriptions.models import Plan

    tenant = counter.tenant
    tenant.plan = Plan.objects.create(name="Shop", slug="shop-plan", price=D("1"), modules=["pharmacy"])
    tenant.save(update_fields=["plan"])
    counter.user.refresh_from_db()
    client.force_login(counter.user)
    assert client.get("/billing/counter/").status_code == 403
    assert client.get("/pharmacy/register/").status_code == 200
    body = {"lines": [{"medicine": counter.ace.pk, "count": 2}], "payments": [pay(counter.cash, 2)]}
    assert (
        client.post("/pharmacy/till/sell/", json.dumps(body), content_type="application/json").status_code
        == 200
    )
    with tenant_context(tenant):
        assert Sale.objects.get().customer_name == ""
