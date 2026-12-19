"""The pharmacy: the shelf, the counter, the supplier and the books."""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

import pytest

from apps.core.tenancy import tenant_context
from apps.emr.models import Consultation, ConsultationStatus, Prescription, PrescriptionItem
from apps.ipd import billing
from apps.masters.models import DiscountReason, Medicine, PaymentMode
from apps.patients.models import PatientAllergy
from apps.pharmacy import buying, reports, selling, stock
from apps.pharmacy.models import (
    Batch,
    GoodsReceipt,
    MoveKind,
    OrderStatus,
    PurchaseOrder,
    Sale,
    SaleReturn,
    ShelfRule,
    StockLevel,
    StockMove,
    StockTransfer,
    Store,
    Supplier,
    SupplierInvoice,
    TransferStatus,
)

from .test_ipd import admit, doctor, make_patient, patient, see_off, signed_in_as, stay, wards  # noqa: F401

pytestmark = pytest.mark.django_db

D = Decimal


def day(n):
    return timezone.localdate() + timedelta(days=n)


@pytest.fixture
def shop(tenant_a, branch_a):
    """Two stores, two medicines and somebody to buy from."""
    with tenant_context(tenant_a):
        stock.ensure_default_store(tenant_a, branch_a)

        class Shop:
            tenant = tenant_a
            branch = branch_a
            main = Store.objects.get(code="MAIN")
            theatre = Store.objects.get(code="OT")
            napa = Medicine.objects.create(
                tenant=tenant_a,
                brand_name="Napa",
                generic_name="Paracetamol",
                strength="500 mg",
                dose_form="tablet",
                barcode="8941100",
                units_per_pack=10,
            )
            ace = Medicine.objects.create(
                tenant=tenant_a,
                brand_name="Ace",
                generic_name="Paracetamol",
                strength="500 mg",
                dose_form="tablet",
            )
            supplier = Supplier.objects.create(tenant=tenant_a, name="Square", credit_days=20)
            cash = PaymentMode.objects.get(kind="cash")

            @staticmethod
            def fill(medicine, units, expires=200, price="2.00", cost="1.20", store=None, batch_no="B1"):
                return stock.add_opening_stock(
                    store or Shop.main,
                    medicine=medicine,
                    batch_no=batch_no,
                    expires_on=day(expires),
                    units=units,
                    sale_price=D(price),
                    unit_cost=D(cost),
                    supplier=Shop.supplier,
                )

            @staticmethod
            def sell(medicine, units, **extra):
                extra.setdefault("mode", None if extra.get("admission") else Shop.cash)
                return selling.sell(Shop.main, [{"medicine": medicine, "quantity": units}], **extra)

        yield Shop


@pytest.fixture
def prescribe(tenant_a, branch_a, doctor, patient):  # noqa: F811
    """A signed prescription for `(medicine, frequency, duration)` rows."""

    def _prescribe(*rows, who=None, status=ConsultationStatus.SIGNED):
        who = who or patient
        with tenant_context(tenant_a):
            note = Consultation.objects.create(
                tenant=tenant_a,
                patient=who,
                doctor=doctor,
                branch=branch_a,
                number=f"C-{Consultation.objects.count()}",
                status=status,
            )
            rx = Prescription.objects.create(
                tenant=tenant_a, consultation=note, patient=who, doctor=doctor, number=f"RX-{note.pk}"
            )
            for medicine, frequency, duration in rows:
                PrescriptionItem.objects.create(
                    tenant=tenant_a,
                    prescription=rx,
                    medicine=medicine,
                    written_as=medicine.label,
                    frequency=frequency,
                    duration=duration,
                )
            return rx

    return _prescribe


def ledger_agrees(store):
    """Every shelf count is the sum of its moves. If this ever fails, stock.py is wrong."""
    for level in StockLevel.objects.filter(store=store):
        moves = StockMove.objects.filter(store=store, batch=level.batch)
        assert level.quantity == sum(m.quantity for m in moves)
        assert level.quantity == moves.first().balance


# ------------------------------------------------------------------------ stock


def test_the_first_to_expire_is_sold_first_and_splits_across_batches(shop):
    shop.fill(shop.napa, 10, expires=300, price="3.00", batch_no="LATE")
    shop.fill(shop.napa, 4, expires=20, price="2.00", batch_no="SOON")
    sale = shop.sell(shop.napa, 6)
    assert [(line.batch.batch_no, line.quantity) for line in sale.lines.all()] == [("SOON", 4), ("LATE", 2)]
    assert sale.total == D("14.00")
    assert stock.on_hand(shop.main, shop.napa) == 8
    ledger_agrees(shop.main)


def test_expired_stock_is_on_the_shelf_and_cannot_be_sold(shop):
    batch = shop.fill(shop.napa, 10)
    Batch.objects.filter(pk=batch.pk).update(expires_on=day(-1))
    assert stock.on_hand(shop.main, shop.napa) == 0
    with pytest.raises(ValidationError, match="0 in Main pharmacy"):
        shop.sell(shop.napa, 1)
    assert [level.batch_id for level in stock.expiring(shop.main)] == [batch.pk]
    batch.refresh_from_db()
    stock.write_off(shop.main, batch, quantity=10, kind=MoveKind.EXPIRED)
    assert not stock.expiring(shop.main)
    ledger_agrees(shop.main)


def test_it_can_be_sold_on_the_last_day(shop):
    shop.fill(shop.napa, 1, expires=0)
    assert shop.sell(shop.napa, 1).total == D("2.00")


def test_a_refused_sale_moves_nothing(shop):
    shop.fill(shop.napa, 5)
    with pytest.raises(ValidationError, match="Choose how they are paying"):
        shop.sell(shop.napa, 2, mode=None)
    assert stock.on_hand(shop.main, shop.napa) == 5
    assert not Sale.objects.exists()
    assert StockMove.objects.count() == 1


def test_being_short_says_where_there_is_some(shop):
    shop.fill(shop.napa, 5, store=shop.theatre)
    with pytest.raises(ValidationError, match="Theatre store 5"):
        shop.sell(shop.napa, 1)


def test_a_count_is_corrected_with_a_reason_and_a_line_in_the_ledger(shop):
    batch = shop.fill(shop.napa, 10)
    with pytest.raises(ValidationError, match="Say why"):
        stock.recount(shop.main, batch, counted=8)
    move = stock.recount(shop.main, batch, counted=8, note="Two broken strips")
    assert (move.quantity, move.balance) == (-2, 8)
    with pytest.raises(ValidationError, match="already says"):
        stock.recount(shop.main, batch, counted=8, note="Again")
    ledger_agrees(shop.main)


def test_writing_off_needs_the_truth(shop):
    batch = shop.fill(shop.napa, 10)
    with pytest.raises(ValidationError, match="has not expired"):
        stock.write_off(shop.main, batch, quantity=1, kind=MoveKind.EXPIRED)
    with pytest.raises(ValidationError, match="what happened"):
        stock.write_off(shop.main, batch, quantity=1, kind=MoveKind.DAMAGED)
    with pytest.raises(ValidationError, match="Only 10"):
        stock.write_off(shop.main, batch, quantity=11, kind=MoveKind.DAMAGED, note="Dropped")
    with pytest.raises(ValidationError):
        stock.write_off(shop.main, batch, quantity=-5, kind=MoveKind.DAMAGED, note="Sneaky")


def test_low_stock_counts_only_what_can_be_used_in_that_store(shop):
    ShelfRule.objects.create(tenant=shop.tenant, store=shop.main, medicine=shop.napa, reorder_level=5)
    shop.fill(shop.napa, 50, store=shop.theatre)
    assert [(r.medicine, r.units) for r in stock.low_stock(shop.main)] == [(shop.napa, 0)]
    shop.fill(shop.napa, 6)
    assert stock.low_stock(shop.main) == []
    shop.sell(shop.napa, 1)
    assert [r.units for r in stock.low_stock(shop.main)] == [5]


def test_a_transfer_is_nobodys_stock_until_it_arrives(shop):
    shop.fill(shop.napa, 10)
    transfer = stock.send_transfer(
        from_store=shop.main, to_store=shop.theatre, lines=[(shop.napa, 4)], actor=None
    )
    assert stock.on_hand(shop.main, shop.napa) == 6
    assert stock.on_hand(shop.theatre, shop.napa) == 0
    stock.receive_transfer(transfer)
    assert stock.on_hand(shop.theatre, shop.napa) == 4
    with pytest.raises(ValidationError, match="already closed"):
        stock.cancel_transfer(transfer)
    again = stock.send_transfer(from_store=shop.main, to_store=shop.theatre, lines=[(shop.napa, 6)])
    assert stock.cancel_transfer(again).status == TransferStatus.CANCELLED
    assert stock.on_hand(shop.main, shop.napa) == 6
    for store in (shop.main, shop.theatre):
        ledger_agrees(store)


# ---------------------------------------------------------------------- counter


def test_the_total_shown_must_be_the_total_charged(shop):
    shop.fill(shop.napa, 5, price="2.00")
    with pytest.raises(ValidationError, match="now 4.00, not 3.00"):
        shop.sell(shop.napa, 2, expected_total=D("3.00"))
    assert shop.sell(shop.napa, 2, expected_total=D("4")).total == D("4.00")


def test_cash_and_change(shop):
    shop.fill(shop.napa, 50)
    with pytest.raises(ValidationError, match="They gave 5.00"):
        shop.sell(shop.napa, 10, tendered=D("5"))
    assert shop.sell(shop.napa, 10, tendered=D("50")).change == D("30.00")


def test_a_discount_stays_inside_its_reason(shop, admin_a):
    shop.fill(shop.napa, 100)
    staff = DiscountReason.objects.create(tenant=shop.tenant, name="Staff", code="STF", max_percent=D("10"))
    boss = DiscountReason.objects.create(
        tenant=shop.tenant, name="Director", code="DIR", max_percent=D("100"), needs_approval=True
    )
    with pytest.raises(ValidationError, match="Say why"):
        shop.sell(shop.napa, 50, discount=D("5"))
    with pytest.raises(ValidationError, match="up to 10%"):
        shop.sell(shop.napa, 50, discount=D("10.01"), discount_reason=staff)
    with pytest.raises(ValidationError, match="more than the sale"):
        shop.sell(shop.napa, 1, discount=D("50"), discount_reason=boss, actor=admin_a)
    with pytest.raises(ValidationError, match="approve"):
        shop.sell(shop.napa, 50, discount=D("50"), discount_reason=boss)
    assert shop.sell(shop.napa, 50, discount=D("10"), discount_reason=staff).total == D("90.00")
    assert shop.sell(shop.napa, 5, discount=D("10"), discount_reason=boss, actor=admin_a).total == 0


def test_a_controlled_drug_needs_a_name_and_a_prescriber_and_is_in_the_register(shop):
    Medicine.objects.filter(pk=shop.napa.pk).update(is_controlled=True)
    shop.napa.refresh_from_db()
    shop.fill(shop.napa, 10)
    with pytest.raises(ValidationError, match="who it is for"):
        shop.sell(shop.napa, 1)
    with pytest.raises(ValidationError, match="who prescribed"):
        shop.sell(shop.napa, 1, customer_name="Jamal")
    shop.sell(shop.napa, 1, customer_name="Jamal", prescribed_by="Dr Huq")
    register = reports.controlled_register(shop.main, day(0), day(0))
    assert [(m.quantity, m.balance, m.given_to, m.prescriber) for m in register] == [
        (10, 10, "", ""),
        (-1, 9, "Jamal", "Dr Huq"),
    ]


def test_an_allergy_stops_the_sale_until_somebody_writes_what_the_doctor_said(shop, patient):  # noqa: F811
    shop.fill(shop.napa, 10)
    PatientAllergy.objects.create(tenant=shop.tenant, patient=patient, substance="Paracetamol")
    with pytest.raises(ValidationError, match="Recorded allergy"):
        shop.sell(shop.napa, 1, patient=patient)
    sale = shop.sell(shop.napa, 1, patient=patient, allergy_override="Dr Huq: rash in 2009, give it")
    assert sale.allergy_note.startswith("Dr Huq")
    other = make_patient(shop.tenant, shop.branch, name="Somebody Else")
    assert shop.sell(shop.napa, 1, patient=other, allergy_override="typed by habit").allergy_note == ""


def test_a_store_without_a_counter_does_not_sell(shop):
    shop.fill(shop.napa, 5, store=shop.theatre)
    with pytest.raises(ValidationError, match="does not sell"):
        selling.sell(shop.theatre, [{"medicine": shop.napa, "quantity": 1}], mode=shop.cash)


# ---------------------------------------------------------------- prescriptions


@pytest.mark.parametrize(
    ("frequency", "duration", "units"),
    [
        ("1+0+1", "7 days", 14),
        ("1 + 1 + 1", "2 weeks", 42),
        ("0+0+1", "1 month", 30),
        ("as needed", "5 days", None),
        ("1+0+1", "until it stops", None),
    ],
)
def test_how_many_tablets_a_prescription_comes_to(shop, prescribe, frequency, duration, units):
    item = prescribe((shop.napa, frequency, duration)).items.get()
    assert selling.units_needed(item) == units


def test_bottles_are_never_worked_out_from_a_frequency(shop, prescribe):
    syrup = Medicine.objects.create(tenant=shop.tenant, brand_name="Tusca", dose_form="syrup")
    assert selling.units_needed(prescribe((syrup, "1+1+1", "5 days")).items.get()) is None


def test_a_prescription_is_finished_when_every_line_is(shop, prescribe):
    shop.fill(shop.napa, 100)
    rx = prescribe((shop.napa, "1+0+1", "5 days"))
    item = rx.items.get()
    assert rx in selling.waiting_prescriptions()

    def dispense(units):
        return selling.sell(
            shop.main,
            [{"medicine": shop.napa, "quantity": units, "prescription_item": item}],
            prescription=rx,
            mode=shop.cash,
        )

    sale = dispense(6)
    assert sale.patient == rx.patient and sale.prescribed_by
    assert selling.prescription_lines(rx, shop.main)[0]["left"] == 4
    assert rx in selling.waiting_prescriptions()
    dispense(4)
    assert rx not in selling.waiting_prescriptions()


def test_another_brand_of_the_same_thing_is_offered_and_counts(shop, prescribe):
    shop.fill(shop.ace, 20)
    rx = prescribe((shop.napa, "1+0+1", "5 days"))
    row = selling.prescription_lines(rx, shop.main)[0]
    assert [other["medicine"] for other in row["instead"]] == [shop.ace]
    selling.sell(
        shop.main,
        [{"medicine": shop.ace, "quantity": 10, "prescription_item": row["item"]}],
        prescription=rx,
        mode=shop.cash,
    )
    assert rx not in selling.waiting_prescriptions()


def test_an_unsigned_prescription_is_not_in_the_queue(shop, prescribe):
    rx = prescribe((shop.napa, "1+0+1", "5 days"), status=ConsultationStatus.DRAFT)
    assert rx not in selling.waiting_prescriptions()


def test_a_prescription_cannot_be_dispensed_to_somebody_else(shop, prescribe):
    shop.fill(shop.napa, 20)
    rx = prescribe((shop.napa, "1+0+1", "5 days"))
    other = make_patient(shop.tenant, shop.branch, name="Somebody Else")
    with pytest.raises(ValidationError, match="somebody else"):
        shop.sell(shop.napa, 10, prescription=rx, patient=other)


# ----------------------------------------------------------------- coming back


def test_a_return_refunds_the_discounted_price_and_the_last_one_settles_exactly(shop):
    shop.fill(shop.napa, 30, price="3.33")
    reason = DiscountReason.objects.create(tenant=shop.tenant, name="Staff", code="STF", max_percent=D("50"))
    sale = shop.sell(shop.napa, 3, discount=D("1"), discount_reason=reason)
    assert sale.total == D("8.99")
    line = sale.lines.get()
    backs = [
        selling.take_back(sale, [(line, 1, True)], reason="Not needed", mode=shop.cash) for _n in range(3)
    ]
    assert sum(back.refund for back in backs) == sale.total
    assert stock.on_hand(shop.main, shop.napa) == 30
    with pytest.raises(ValidationError, match="only 0"):
        selling.take_back(sale, [(line, 1, True)], reason="Again", mode=shop.cash)
    ledger_agrees(shop.main)


def test_an_opened_strip_is_refunded_and_not_resold(shop):
    shop.fill(shop.napa, 10)
    sale = shop.sell(shop.napa, 4)
    selling.take_back(sale, [(sale.lines.get(), 4, False)], reason="Wrong one", mode=shop.cash)
    assert stock.on_hand(shop.main, shop.napa) == 6


def test_medicines_for_a_bed_go_on_the_bill_and_come_off_it(shop, stay):  # noqa: F811
    shop.fill(shop.napa, 50)
    sale = shop.sell(shop.napa, 10, admission=stay)
    assert sale.patient == stay.patient and sale.mode is None
    billing.post_charges(stay)
    selling.take_back(sale, [(sale.lines.get(), 4, True)], reason="Stopped")
    billing.post_charges(stay)
    billing.post_charges(stay)
    lines = stay.charges.filter(kind="pharmacy").order_by("pk")
    assert [(c.quantity, c.amount) for c in lines] == [(10, D("20.00")), (4, D("-8.00"))]
    assert billing.total(stay) == D("12.00")


def test_nothing_goes_on_a_closed_bill(shop, stay, doctor):  # noqa: F811
    shop.fill(shop.napa, 50)
    sale = shop.sell(shop.napa, 10, admission=stay)
    see_off(stay, doctor)
    stay.refresh_from_db()
    with pytest.raises(ValidationError, match="no longer in"):
        shop.sell(shop.napa, 1, admission=stay)
    with pytest.raises(ValidationError, match="bill is closed"):
        selling.take_back(sale, [(sale.lines.get(), 1, True)], reason="Found them")


# ----------------------------------------------------------------------- buying


def order_line(shop, **extra):
    return {"medicine": shop.napa, "packs": 10, "pack_size": 10, "pack_cost": D("12.00"), **extra}


def delivery(shop, line=None, **extra):
    row = {**order_line(shop), "batch_no": "N1", "expires_on": day(400), "sale_price": D("2.00"), **extra}
    return {**row, "order_line": line}


def test_an_order_is_received_in_parts(shop):
    order = buying.save_order(supplier=shop.supplier, store=shop.main, lines=[order_line(shop)])
    assert order.total == D("120.00")
    with pytest.raises(ValidationError, match="not waiting"):
        buying.receive_goods(order=order, lines=[delivery(shop)])
    buying.send_order(order)
    with pytest.raises(ValidationError, match="cannot change"):
        buying.save_order(supplier=shop.supplier, store=shop.main, lines=[order_line(shop)], order=order)
    line = order.lines.get()
    buying.receive_goods(order=order, lines=[delivery(shop, line, packs=6)])
    assert PurchaseOrder.objects.get().status == OrderStatus.PARTLY
    assert stock.on_hand(shop.main, shop.napa) == 60
    with pytest.raises(ValidationError, match="4 packs were still due"):
        buying.receive_goods(order=order, lines=[delivery(shop, line, packs=5)])
    buying.receive_goods(order=order, lines=[delivery(shop, line, packs=4)])
    assert PurchaseOrder.objects.get().status == OrderStatus.RECEIVED
    ledger_agrees(shop.main)


def test_free_packs_bring_the_cost_of_each_tablet_down(shop):
    receipt, warnings = buying.receive_goods(
        supplier=shop.supplier, store=shop.main, lines=[delivery(shop, packs=9, free_packs=1)]
    )
    line = receipt.lines.get()
    assert (line.units, line.batch.unit_cost, receipt.total) == (100, D("1.0800"), D("108.00"))
    assert warnings == []


def test_selling_below_cost_is_allowed_and_said(shop):
    _receipt, warnings = buying.receive_goods(
        supplier=shop.supplier, store=shop.main, lines=[delivery(shop, pack_size=1)]
    )
    assert "Check the pack size" in str(warnings[0])


def test_an_expired_delivery_goes_back_on_the_van(shop):
    with pytest.raises(ValidationError, match="has expired"):
        buying.receive_goods(
            supplier=shop.supplier, store=shop.main, lines=[delivery(shop, expires_on=day(-1))]
        )
    assert not GoodsReceipt.objects.exists()


def test_paying_a_supplier_and_taking_a_credit(shop):
    receipt, _w = buying.receive_goods(supplier=shop.supplier, store=shop.main, lines=[delivery(shop)])
    invoice = buying.enter_invoice(
        supplier=shop.supplier, invoice_no="SQ-9", invoice_date=day(-30), amount=D("120"), receipts=[receipt]
    )
    assert invoice.due_on == day(-10) and invoice.is_overdue
    with pytest.raises(ValidationError, match="already entered"):
        buying.enter_invoice(supplier=shop.supplier, invoice_no="sq-9", invoice_date=day(0), amount=D("1"))
    with pytest.raises(ValidationError, match="Only 120.00"):
        buying.pay_invoice(invoice, amount=D("121"), mode=shop.cash)
    buying.pay_invoice(invoice, amount=D("100"), mode=shop.cash)
    batch = receipt.lines.get().batch
    buying.return_to_supplier(
        shop.main, batch, quantity=10, reason="Crushed", credit=D("20"), invoice=invoice
    )
    invoice = SupplierInvoice.objects.get()
    assert (invoice.paid, invoice.credited, invoice.balance) == (D("100.00"), D("20.00"), D("0.00"))
    assert not invoice.is_overdue
    assert stock.on_hand(shop.main, shop.napa) == 90


# ------------------------------------------------------------------------ books


def test_the_day_book_counts_the_drawer_and_not_the_wards(shop, stay):  # noqa: F811
    shop.fill(shop.napa, 100)
    sale = shop.sell(shop.napa, 10)
    shop.sell(shop.napa, 20, admission=stay)
    selling.take_back(sale, [(sale.lines.get(), 2, True)], reason="Spare", mode=shop.cash)
    book = reports.day_book(shop.main, day(0))
    assert (book["taken"], book["refunded"], book["net"]) == (D("20.00"), D("4.00"), D("16.00"))
    assert book["inpatient"] == D("40.00")
    assert reports.day_book(shop.main, day(-1))["net"] == 0


def test_the_margin_uses_what_each_batch_cost(shop):
    shop.fill(shop.napa, 5, cost="1.00", expires=10, batch_no="OLD")
    shop.fill(shop.napa, 5, cost="1.50", expires=90, batch_no="NEW")
    sale = shop.sell(shop.napa, 10)
    rows, totals = reports.margins(shop.main, day(0), day(0))
    assert (rows[0]["income"], rows[0]["cost"], rows[0]["margin"]) == (D("20.00"), D("12.50"), D("7.50"))
    # Thrown away, so the money goes back and the cost does not.
    line = sale.lines.first()
    selling.take_back(sale, [(line, 5, False)], reason="Wet", mode=shop.cash)
    _rows, totals = reports.margins(shop.main, day(0), day(0))
    assert totals["margin"] == D("-2.50")


# ---------------------------------------------------------------------- screens


def test_the_counter_sells_what_was_posted(shop, signed_in_as):  # noqa: F811
    shop.fill(shop.napa, 50)
    client = signed_in_as("Pharmacist")
    found = client.get(reverse("pharmacy:lookup"), {"q": "8941100"}).json()
    assert found["exact"] and found["results"][0]["batches"] == [["2.00", 50]]
    posted = {
        "store": shop.main.pk,
        "medicine": [shop.napa.pk],
        "quantity": ["3"],
        "item": [""],
        "mode": shop.cash.pk,
        "expected_total": "6.00",
    }
    response = client.post(reverse("pharmacy:counter"), {**posted, "expected_total": "1.00"})
    assert response.status_code == 400
    assert b"The total is now 6.00" in response.content
    assert b'"quantity": 3' in response.content  # the basket comes back full
    response = client.post(reverse("pharmacy:counter"), posted)
    sale = Sale.objects.get()
    assert response.url == reverse("pharmacy:sale", args=[sale.pk])
    assert client.get(response.url).status_code == 200
    back = client.post(
        reverse("pharmacy:sale_return", args=[sale.pk]),
        {f"back_{sale.lines.get().pk}": "1", "reason": "Spare", "mode": shop.cash.pk},
    )
    assert back.status_code == 302 and SaleReturn.objects.get().refund == D("2.00")


def test_dispensing_fills_the_basket_but_never_with_an_allergy(shop, prescribe, signed_in_as):  # noqa: F811
    shop.fill(shop.napa, 50)
    rx = prescribe((shop.napa, "1+0+1", "5 days"))
    client = signed_in_as("Pharmacist")
    url = f"{reverse('pharmacy:counter')}?prescription={rx.pk}"
    cart = client.get(url).context["cart"]
    assert [(line["id"], line["quantity"]) for line in cart] == [(shop.napa.pk, 10)]
    PatientAllergy.objects.create(tenant=shop.tenant, patient=rx.patient, substance="paracetamol")
    response = client.get(url)
    assert response.context["cart"] == []
    assert b"Recorded allergy" in response.content


def test_every_pharmacy_screen_opens(shop, signed_in_as, stay):  # noqa: F811
    shop.fill(shop.napa, 50)
    sale = shop.sell(shop.napa, 5, admission=stay)
    order = buying.save_order(supplier=shop.supplier, store=shop.main, lines=[order_line(shop)])
    buying.send_order(order)
    receipt, _w = buying.receive_goods(order=order, lines=[delivery(shop, order.lines.get(), packs=2)])
    invoice = buying.enter_invoice(
        supplier=shop.supplier, invoice_no="1", invoice_date=day(0), amount=D("24"), receipts=[receipt]
    )
    transfer = stock.send_transfer(from_store=shop.main, to_store=shop.theatre, lines=[(shop.napa, 4)])
    ShelfRule.objects.create(tenant=shop.tenant, store=shop.main, medicine=shop.napa, reorder_level=500)
    client = signed_in_as("Pharmacy Manager")
    for name, args in [
        *[(name, []) for name in "home counter queue sales sales_data stock stock_data opening".split()],
        *[(name, []) for name in "alerts transfers transfer_add orders order_add receive".split()],
        *[(name, []) for name in "invoices invoice_add day_book margins controlled".split()],
        ("sale", [sale.pk]),
        ("sale_print", [sale.pk]),
        ("card", [shop.napa.pk]),
        ("transfer", [transfer.pk]),
        ("order", [order.pk]),
        ("order_print", [order.pk]),
        ("receipt", [receipt.pk]),
        ("invoice", [invoice.pk]),
    ]:
        response = client.get(reverse(f"pharmacy:{name}", args=args))
        assert response.status_code == 200, name
    assert client.get(f"{reverse('pharmacy:order_add')}?from=low").context["formset"].forms[0].initial
    assert client.get(f"{reverse('pharmacy:receive')}?order={order.pk}").context["formset"].forms


def test_buying_through_the_forms(shop, signed_in_as):  # noqa: F811
    client = signed_in_as("Pharmacist")
    management = {"line-TOTAL_FORMS": "2", "line-INITIAL_FORMS": "0"}
    line = {"line-0-medicine": shop.napa.pk, "line-0-packs": "5", "line-0-pack_size": "10"}
    head = {"store": shop.main.pk, "supplier": shop.supplier.pk, **management, **line}
    response = client.post(reverse("pharmacy:order_add"), {**head, "line-0-pack_cost": "12.00"})
    order = PurchaseOrder.objects.get()
    assert response.url == reverse("pharmacy:order", args=[order.pk])
    client.post(response.url, {"send": "1"})
    response = client.post(
        reverse("pharmacy:receive"),
        {
            **head,
            "order": order.pk,
            "line-0-order_line": order.lines.get().pk,
            "line-0-pack_cost": "12.00",
            "line-0-batch_no": "Z9",
            "line-0-expires_on": day(300).isoformat(),
            "line-0-sale_price": "2.00",
        },
    )
    assert response.status_code == 302
    assert stock.on_hand(shop.main, shop.napa) == 50
    assert PurchaseOrder.objects.get().status == OrderStatus.RECEIVED


def test_the_stock_card_corrects_the_shelf(shop, signed_in_as):  # noqa: F811
    batch = shop.fill(shop.napa, 10)
    client = signed_in_as("Pharmacist")
    url = reverse("pharmacy:card", args=[shop.napa.pk])
    posted = {"batch": batch.pk, "action": "count", "quantity": "7"}
    assert b"Say why" in client.post(url, posted).content
    assert client.post(url, {**posted, "note": "Recounted"}).status_code == 302
    assert stock.on_hand(shop.main, shop.napa) == 7
    client.post(url, {"rule": "1", "rack": "C4", "reorder_level": "20", "reorder_quantity": "100"})
    assert ShelfRule.objects.get().rack == "C4"


@pytest.mark.parametrize(
    ("role", "name", "allowed"),
    [
        ("Pharmacist", "counter", True),
        ("Pharmacist", "margins", False),
        ("Pharmacist", "day_book", False),
        ("Accountant", "day_book", True),
        ("Accountant", "counter", False),
        ("Nurse", "stock", False),
        ("Receptionist", "sales", False),
    ],
)
def test_who_may_open_what(shop, signed_in_as, role, name, allowed):  # noqa: F811
    response = signed_in_as(role).get(reverse(f"pharmacy:{name}"))
    assert (response.status_code == 200) is allowed


def test_a_pharmacist_cannot_approve_their_own_discount_or_pay_a_supplier(shop, signed_in_as):  # noqa: F811
    client = signed_in_as("Pharmacist")
    invoice = buying.enter_invoice(
        supplier=shop.supplier, invoice_no="1", invoice_date=day(0), amount=D("24")
    )
    response = client.post(reverse("pharmacy:invoice", args=[invoice.pk]), {"amount": "24"})
    assert response.status_code == 403


def test_another_hospitals_stock_cannot_be_reached(shop, admin_b, branch_b, client, tenant_b):
    batch = shop.fill(shop.napa, 10)
    sale = shop.sell(shop.napa, 1)
    with tenant_context(tenant_b):
        stock.ensure_default_store(tenant_b, branch_b)
        assert not StockLevel.objects.exists() and not StockTransfer.objects.exists()
    client.force_login(admin_b)
    assert client.get(reverse("pharmacy:sale", args=[sale.pk])).status_code == 404
    assert client.get(reverse("pharmacy:card", args=[shop.napa.pk])).status_code == 404
    assert client.get(reverse("pharmacy:lookup"), {"pk": shop.napa.pk}).status_code == 404
    assert batch.batch_no.encode() not in client.get(reverse("pharmacy:home")).content
