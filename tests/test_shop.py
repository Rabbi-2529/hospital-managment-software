"""MediPOS M3 and M4 in the hospital: shop customers, dues, offers, quotations and points;
expiry, suggested orders, stock counts and requests between stores."""

import json
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

import pytest

from apps.billing import cash
from apps.core.tenancy import tenant_context
from apps.notifications.models import Message
from apps.pharmacy import customers, selling, shelf, stock
from apps.pharmacy.models import (
    Batch,
    CountStatus,
    Customer,
    MoveKind,
    Promotion,
    Quotation,
    RequestStatus,
    ShelfRule,
    StockLevel,
)

from .test_ipd import doctor, make_patient, patient, wards  # noqa: F401
from .test_pharmacy import shop  # noqa: F401
from .test_till import counter, pay, ring  # noqa: F401

pytestmark = pytest.mark.django_db
D = Decimal


@pytest.fixture
def regular(counter):  # noqa: F811
    """A shop customer, not a patient: may owe 100, gets 5% off, and has points."""
    with tenant_context(counter.tenant):
        counter.main.points_per_100, counter.main.point_value = 10, D("1.00")
        counter.main.save()
        counter.customer = Customer.objects.create(
            tenant=counter.tenant,
            name="Rahim Uddin",
            phone="01711000000",
            credit_limit=D("100"),
            discount_percent=D("5"),
            points=20,
        )
    return counter


def expired(shop_, units):
    """A batch of Ace that ran out last week: added while good, then aged."""
    batch = shop_.fill(shop_.ace, units, expires=30, batch_no="GONE")
    Batch.objects.filter(pk=batch.pk).update(expires_on=timezone.localdate() - timedelta(days=5))
    batch.refresh_from_db()
    return batch


def lines_of(shop_, medicine, count, **extra):
    return [{"medicine": medicine.pk, "count": count, **extra}]


# ---------------------------------------------------------------- customers


def test_a_customers_usual_discount_needs_no_reason(regular):
    sale = ring(
        regular,
        lines_of(regular, regular.ace, 20),
        [pay(regular.cash, 19)],
        customer=regular.customer.pk,
        discount="1.00",
    )
    assert (sale.subtotal, sale.discount, sale.total) == (D("20.00"), D("1.00"), D("19.00"))
    assert sale.customer_name == "Rahim Uddin" and sale.customer_phone == "01711000000"
    # More than their 5% still needs a reason.
    with pytest.raises(Exception, match="why there is a discount"):
        ring(
            regular,
            lines_of(regular, regular.ace, 20),
            [pay(regular.cash, 18)],
            customer=regular.customer.pk,
            discount="2.00",
        )


def test_a_running_promotion_needs_no_reason_and_is_kept_on_the_line(regular):
    with tenant_context(regular.tenant):
        promo = Promotion.objects.create(
            tenant=regular.tenant, name="Winter", percent=D("10"), starts_on=timezone.localdate()
        )
        promo.medicines.add(regular.ace)
    sale = ring(regular, lines_of(regular, regular.ace, 10, discount_percent="10"), [pay(regular.cash, 9)])
    with tenant_context(regular.tenant):
        line = sale.lines.get()
        assert line.promotion == promo and line.discount == D("1.00") and sale.total == D("9.00")
    # Beyond the promotion is a discount like any other.
    with pytest.raises(Exception, match="why there is a discount"):
        ring(regular, lines_of(regular, regular.ace, 10, discount_percent="20"), [pay(regular.cash, 8)])


def test_points_are_earned_on_what_was_paid_and_spent_later(regular):
    sale = ring(
        regular,
        lines_of(regular, regular.ace, 40),
        [pay(regular.cash, 30)],
        customer=regular.customer.pk,
        points=10,
    )
    # 40.00 less 10 points at 1.00 each = 30.00 taken; 10 points a hundred on that = 3.
    assert (sale.points_used, sale.points_paid, sale.points_earned) == (10, D("10.00"), 3)
    walk_in = ring(regular, lines_of(regular, regular.ace, 5), [pay(regular.cash, 5)])
    assert walk_in.points_earned == 0  # nobody to give them to
    with tenant_context(regular.tenant):
        regular.customer.refresh_from_db()
        assert regular.customer.points == 13
    with pytest.raises(Exception, match="has 13 points"):
        ring(regular, lines_of(regular, regular.ace, 5), [], customer=regular.customer.pk, points=14)


def test_leaving_it_on_account_within_the_limit_and_collecting_it(regular):
    sale = ring(regular, lines_of(regular, regular.ace, 40), [], customer=regular.customer.pk, due="40.00")
    with tenant_context(regular.tenant):
        regular.customer.refresh_from_db()
        assert sale.due == D("40.00") and regular.customer.balance == D("40.00")
        assert regular.customer.room == D("60.00")
    with pytest.raises(Exception, match="may owe up to 100"):
        # 31 Napa is 62.50; 61.00 of it would take them past their limit.
        ring(regular, lines_of(regular, regular.napa, 31), [], customer=regular.customer.pk, due="61.00")
    with tenant_context(regular.tenant):
        paid = customers.collect(
            regular.customer, store=regular.main, amount=D("25"), mode=regular.cash, actor=regular.user
        )
        assert paid.shift == regular.shift and paid.number.startswith("DUE")
        assert regular.customer.balance == D("15.00")
        rows = customers.ledger(regular.customer)
        assert [row["balance"] for row in rows] == [D("40.00"), D("15.00")]
        with pytest.raises(Exception, match="owes 15.00"):
            customers.collect(
                regular.customer, store=regular.main, amount=D("16"), mode=regular.cash, actor=regular.user
            )
        assert cash.shift_figures(regular.shift)["expected"] == D("525.00")


def test_only_a_customer_may_leave_it_on_account(counter):  # noqa: F811
    with pytest.raises(Exception, match="Only a customer"):
        ring(counter, lines_of(counter, counter.ace, 5), [], due="5.00")


def test_a_return_comes_off_the_account_first(regular):
    sale = ring(
        regular,
        lines_of(regular, regular.ace, 40),
        [pay(regular.cash, 10)],
        customer=regular.customer.pk,
        due="30.00",
    )
    with tenant_context(regular.tenant):
        line = sale.lines.get()
        back = selling.take_back(sale, [(line, 20, True)], reason="Not needed", actor=regular.user)
        assert (back.to_account, back.refund) == (D("20.00"), D("0.00"))
        regular.customer.refresh_from_db()
        assert regular.customer.balance == D("10.00")


# ----------------------------------------------------------------- quotations


def test_a_quotation_is_scanned_and_sold_once(client, regular):
    client.force_login(regular.user)
    made = client.post(
        "/pharmacy/till/quote/",
        json.dumps({"lines": lines_of(regular, regular.ace, 6), "customer": regular.customer.pk}),
        content_type="application/json",
    ).json()
    assert made["number"].startswith("QT")
    assert client.get(made["print"]).status_code == 200
    scanned = client.get("/pharmacy/till/search/", {"q": made["number"]}).json()["quotation"]
    assert scanned["problem"] == "" and scanned["lines"][0]["count"] == 6
    assert scanned["customer"]["name"] == "Rahim Uddin"
    sale = ring(
        regular, lines_of(regular, regular.ace, 6), [pay(regular.cash, 6)], quotation=made["quotation"]
    )
    with tenant_context(regular.tenant):
        assert Quotation.objects.get(pk=made["quotation"]).sale == sale
    again = client.get("/pharmacy/till/search/", {"q": made["number"]}).json()["quotation"]
    assert "sold already" in again["problem"]


def test_an_old_quotation_cannot_be_sold(regular):
    with tenant_context(regular.tenant):
        quote = customers.quote(
            regular.main, {"lines": lines_of(regular, regular.ace, 2)}, actor=regular.user
        )
        Quotation.objects.filter(pk=quote.pk).update(valid_until=timezone.localdate() - timedelta(days=1))
    with pytest.raises(Exception, match="ran out"):
        ring(regular, lines_of(regular, regular.ace, 2), [pay(regular.cash, 2)], quotation=quote.pk)


# --------------------------------------------------------- the bill by SMS


def test_the_bill_link_is_skipped_with_no_gateway_and_opens_without_signing_in(client, regular):
    sale = ring(
        regular, lines_of(regular, regular.ace, 3), [pay(regular.cash, 3)], customer=regular.customer.pk
    )
    client.force_login(regular.user)
    said = client.post(
        "/pharmacy/till/text/", json.dumps({"sale": sale.pk}), content_type="application/json"
    ).json()
    assert said["state"] == "skipped" and "No gateway" in said["said"]
    with tenant_context(regular.tenant):
        message = Message.objects.get(event="pharmacy_receipt")
        assert message.to == "01711000000" and sale.number in message.body
    token = customers.receipt_token(sale)
    client.logout()
    page = client.get(f"/r/{token}/")
    assert page.status_code == 200 and sale.number in page.content.decode()
    assert client.get(f"/r/{token[:-2]}xx/").status_code == 404


# ---------------------------------------------------------------- shelf work


def test_expired_stock_is_written_off_and_the_rest_sent_back(regular):
    with tenant_context(regular.tenant):
        gone = expired(regular, 10)
        soon = regular.fill(regular.ace, 8, expires=20, batch_no="SOON")
        gone_level = StockLevel.objects.get(batch=gone, store=regular.main)
        soon_level = StockLevel.objects.get(batch=soon, store=regular.main)
        count, value = shelf.clear_expired(regular.main, [gone_level.pk, soon_level.pk], actor=regular.user)
        assert (count, value) == (1, D("12.00"))  # the one that has expired, at 1.20
        notes = shelf.send_back(regular.main, [soon_level.pk], reason="Short expiry", actor=regular.user)
        assert len(notes) == 1
        soon_level.refresh_from_db()
        assert soon_level.quantity == 0
        today = timezone.localdate()
        report = shelf.written_off(regular.main, today, today)
        assert report["total"] == D("12.00") and len(report["rows"]) == 1


def test_running_out_suggests_what_to_order(regular):
    with tenant_context(regular.tenant):
        ShelfRule.objects.create(
            tenant=regular.tenant, store=regular.main, medicine=regular.ace, reorder_level=60
        )
    ring(regular, lines_of(regular, regular.ace, 30), [pay(regular.cash, 30)])
    with tenant_context(regular.tenant):
        rule = next(r for r in shelf.running_out(regular.main) if r.medicine_id == regular.ace.pk)
        # 30 sold in the last 30 days: 1 a day, 20 left.
        assert rule.per_day == D("1.0") and rule.days_left == 20
        # Twice the reorder level beats ten more than the month's rate would ask for.
        assert rule.suggested == 120


def test_a_count_moves_only_what_was_found_or_missing(regular):
    with tenant_context(regular.tenant):
        count = shelf.start_count(regular.main, actor=regular.user)
        lines = {line.batch.batch_no: line for line in count.lines.select_related("batch")}
        assert lines["OLD"].expected == 30
        # A sale while counting.
    ring(regular, lines_of(regular, regular.napa, 5), [pay(regular.cash, 10)])
    with tenant_context(regular.tenant):
        shelf.keep_counts(count, {lines["OLD"].pk: 28, lines["NEW"].pk: 201})
        count = shelf.post_count(count, actor=regular.user)
        assert count.status == CountStatus.POSTED
        # OLD: 30 expected, 28 counted, 5 sold since -> 23. NEW: one more found.
        assert StockLevel.objects.get(batch=regular.old).quantity == 23
        assert StockLevel.objects.get(batch=regular.new).quantity == 201
        assert count.missing_value == D("2.40") and count.found_value == D("1.20")
        with pytest.raises(Exception, match="closed"):
            shelf.keep_counts(count, {lines["OLD"].pk: 1})


def test_a_store_asks_another_for_stock(regular):
    with tenant_context(regular.tenant):
        asked = shelf.ask(
            wanted_at=regular.theatre, asked_of=regular.main, lines=[(regular.ace, 20)], actor=regular.user
        )
        line = asked.lines.get()
        asked = shelf.answer(asked, {line.pk: 15}, actor=regular.user)
        assert asked.status == RequestStatus.SENT and asked.transfer is not None
        assert asked.lines.get().sent == 15
        with pytest.raises(Exception, match="answered already"):
            shelf.refuse(asked, answer_note="No", actor=regular.user)
        other = shelf.ask(
            wanted_at=regular.theatre, asked_of=regular.main, lines=[(regular.ace, 1)], actor=regular.user
        )
        with pytest.raises(Exception, match="Say why"):
            shelf.refuse(other, answer_note="", actor=regular.user)
        assert shelf.refuse(other, answer_note="Keep it", actor=regular.user).status == RequestStatus.REFUSED
        third = shelf.ask(
            wanted_at=regular.theatre, asked_of=regular.main, lines=[(regular.ace, 1)], actor=regular.user
        )
        assert shelf.withdraw(third, actor=regular.user).status == RequestStatus.CANCELLED


# ------------------------------------------------------------------- the pages


def test_every_new_page_opens(client, regular):
    with tenant_context(regular.tenant):
        expired(regular, 4)
        count = shelf.start_count(regular.main, actor=regular.user)
        asked = shelf.ask(
            wanted_at=regular.theatre, asked_of=regular.main, lines=[(regular.ace, 2)], actor=regular.user
        )
        quote = customers.quote(
            regular.main, {"lines": lines_of(regular, regular.ace, 2)}, actor=regular.user
        )
    sale = ring(regular, lines_of(regular, regular.ace, 5), [], customer=regular.customer.pk, due="5.00")
    client.force_login(regular.user)
    pk = regular.customer.pk
    for url in [
        "/pharmacy/customers/",
        "/pharmacy/customers/new/",
        f"/pharmacy/customers/{pk}/",
        f"/pharmacy/customers/{pk}/edit/",
        f"/pharmacy/customers/{pk}/statement/",
        "/pharmacy/promotions/",
        "/pharmacy/promotions/new/",
        "/pharmacy/quotations/",
        f"/pharmacy/quotations/{quote.pk}/print/",
        "/pharmacy/settings/",
        "/pharmacy/stock/expiry/",
        "/pharmacy/reports/written-off/",
        "/pharmacy/counts/",
        f"/pharmacy/counts/{count.pk}/",
        f"/pharmacy/counts/{count.pk}/sheet/",
        "/pharmacy/requests/",
        "/pharmacy/requests/new/",
        f"/pharmacy/requests/{asked.pk}/",
        "/pharmacy/stock/alerts/",
    ]:
        assert client.get(url).status_code == 200, url
    table = client.get("/pharmacy/customers/data/", {"draw": 1, "start": 0, "length": 10, "owing": 1}).json()
    assert table["recordsFiltered"] == 1
    paid = client.post(f"/pharmacy/customers/{pk}/", {"amount": "5", "mode": regular.cash.pk})
    assert paid.status_code == 302
    with tenant_context(regular.tenant):
        payment = regular.customer.payments.get()
    assert client.get(f"/pharmacy/dues/{payment.pk}/print/").status_code == 200
    assert sale.due == D("5.00")


def test_the_expiry_page_writes_off_what_was_ticked(client, regular):
    with tenant_context(regular.tenant):
        gone = expired(regular, 4)
        level = StockLevel.objects.get(batch=gone, store=regular.main)
    client.force_login(regular.user)
    done = client.post("/pharmacy/stock/expiry/", {"action": "write_off", "level": [level.pk]})
    assert done.status_code == 302
    with tenant_context(regular.tenant):
        level.refresh_from_db()
        assert level.quantity == 0
        assert stock.StockMove.objects.filter(batch=gone, kind=MoveKind.EXPIRED).exists()
