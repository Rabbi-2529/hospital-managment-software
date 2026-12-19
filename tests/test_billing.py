"""Patient billing: the journey, the money, the insurers and the doctors' share."""

from datetime import timedelta
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

import pytest

from apps.appointments.models import Appointment
from apps.billing import cash, charges, claims, commission, ledger, reports
from apps.billing.models import (
    Bill,
    BillLine,
    CashShift,
    Claim,
    CommissionEntry,
    Package,
    PackageItem,
    Receipt,
    Refund,
)
from apps.core.tenancy import tenant_context
from apps.ipd import billing as ward_bill
from apps.ipd import leaving
from apps.ipd.models import Outcome
from apps.lab import services as lab
from apps.lab.models import LabSection, LabTest
from apps.masters.models import DiscountReason, Payer, PaymentMode, Service, ServiceCategory, Tax
from apps.patients.models import PatientInsurance
from apps.staff.models import CommissionRule

from .test_ipd import (  # noqa: F401
    admit,
    doctor,
    make_patient,
    patient,
    sign,
    signed_in_as,
    stay,
    wards,
)
from .test_pharmacy import shop  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def desk(tenant_a, branch_a, patient, doctor, admin_a):  # noqa: F811
    """A counter with its drawer open, a price list, and somebody to bill."""
    with tenant_context(tenant_a):
        category = ServiceCategory.objects.create(tenant=tenant_a, name="Tests", code="TSX")
        deals = ServiceCategory.objects.get(tenant=tenant_a, kind="package")
        section = LabSection.objects.create(tenant=tenant_a, name="Blood X", code="BLX")

        def person(name):
            return get_user_model().objects.create_user(
                email=f"{name}@alpha.test", password="x-pass-12345", full_name=name.title(), tenant=tenant_a
            )

        class Desk:
            tenant, branch = tenant_a, branch_a
            boss = admin_a
            cashier = person("cashier1")
            who = patient
            modes = {
                kind: PaymentMode.objects.filter(kind=kind).first()
                for kind in ("cash", "card", "mobile", "credit")
            }

            @staticmethod
            def service(name="Dressing", price="1000", **extra):
                code = f"S{Service.objects.count()}"
                kind = deals if extra.pop("kind", "") == "package" else category
                return Service.objects.create(
                    tenant=tenant_a, category=kind, name=name, code=code, base_price=D(price), **extra
                )

            @classmethod
            def test(cls, price="600", **extra):
                service = cls.service("CBC", price)
                test = LabTest.objects.create(
                    tenant=tenant_a,
                    name="CBC",
                    code=f"T{LabTest.objects.count()}",
                    section=section,
                    service=service,
                    specimen="blood",
                    turnaround_hours=4,
                )
                return lab.place_order(
                    tenant=tenant_a, patient=extra.pop("who", patient), branch=branch_a, tests=[test], **extra
                )

            @staticmethod
            def visit(fee="800", **extra):
                now = timezone.now()
                return Appointment.objects.create(
                    tenant=tenant_a,
                    patient=patient,
                    doctor=doctor,
                    branch=branch_a,
                    start_at=now,
                    end_at=now + timedelta(minutes=15),
                    fee=D(fee),
                    **extra,
                )

            @classmethod
            def bill(cls, *prices, who=None, **extra):
                bill = ledger.open_bill(who or patient, branch=branch_a, actor=cls.cashier)
                for price in prices or ("1000",):
                    bill = ledger.add_service(bill, service=cls.service(price=price, **extra))
                return bill

            @classmethod
            def pay(cls, bill, amount, mode="cash", **extra):
                parts = [{"mode": cls.modes[mode], "amount": D(amount), "reference": "TX1"}]
                return cash.take_payment(bill, parts, actor=cls.cashier, **extra)

            @staticmethod
            def again(thing):
                return type(thing).objects.get(pk=thing.pk)

        Desk.shift = cash.open_shift(user=Desk.cashier, branch=branch_a, opening_cash=500)
        yield Desk


def holds(bill):
    """The sum every bill has to satisfy, whatever was done to it."""
    bill = Bill.objects.get(pk=bill.pk)
    lines = list(bill.lines.standing())
    assert bill.total == sum(line.amount for line in lines)
    assert bill.discount == sum(line.discount for line in lines)
    assert bill.due == bill.total - bill.credited - bill.payer_share - bill.written_off - bill.paid
    return bill


# ------------------------------------------------------------------ the journey


def test_clinic_lab_pharmacy_and_ward_come_to_one_bill_and_one_receipt(  # noqa: PLR0913
    desk,
    shop,  # noqa: F811
    admit,  # noqa: F811
    doctor,  # noqa: F811
    patient,  # noqa: F811
):
    """The done-when of the whole phase."""
    desk.visit("800", visit_kind="consultation")
    desk.test("600", doctor=doctor)
    shop.fill(shop.napa, 100)
    shop.sell(shop.napa, 20, patient=patient, mode=desk.modes["credit"])  # 20 at 2.00
    assert sum(c.amount for c in charges.unbilled_for(patient)) == D("1440.00")

    stay = admit(patient)  # noqa: F811
    cash.take_deposit(
        patient,
        [{"mode": desk.modes["cash"], "amount": D("1000")}],
        branch=desk.branch,
        admission=stay,
        actor=desk.cashier,
    )
    desk.test("500", doctor=doctor)  # ordered on the ward
    shop.sell(shop.napa, 10, patient=patient, admission=stay)
    sign(stay, doctor)
    leaving.order_discharge(stay, outcome=Outcome.RECOVERED)
    stay = ward_bill.finalise_bill(stay)  # noqa: F811
    # One day in the ward: bed 1,000, nursing 200, a test 500, medicines 20.
    bill = ledger.stay_bill(stay)
    assert (bill.number, bill.total) == (stay.bill_number, stay.bill_total)
    assert bill.total == D("1720.00")

    waiting = charges.unbilled_for(patient)
    assert sum(c.amount for c in waiting) == D("1440.00"), "the ward's test is not here as well"
    bill = ledger.add_charges(bill, [c.key for c in waiting])
    assert bill.total == D("3160.00")
    bill = ledger.issue(bill, actor=desk.cashier)
    assert bill.due == D("2160.00"), "the deposit went on by itself"

    receipt = cash.take_payment(
        bill,
        [
            {"mode": desk.modes["cash"], "amount": D("1160")},
            {"mode": desk.modes["mobile"], "amount": D("1000"), "reference": "BK77"},
        ],
        actor=desk.cashier,
    )
    bill = holds(bill)
    assert (receipt.amount, bill.due, bill.paid) == (D("2160.00"), 0, D("3160.00"))
    assert charges.unbilled_for(patient) == []
    kinds = {line.kind for line in bill.lines.all()}
    assert {"consultation", "lab", "pharmacy", "bed", "nursing"} <= kinds
    stay = desk.again(stay)  # noqa: F811
    assert stay.bill_cleared_at and receipt.number in stay.bill_note
    leaving.release_patient(stay)
    rows, balance = reports.statement(patient)
    assert balance == 0 and len(rows) == 3


def test_every_department_sends_its_charges_and_takes_them_back(desk, patient):  # noqa: F811
    visit, order = desk.visit(), desk.test()
    assert {c.key for c in charges.unbilled_for(patient)} == {
        f"appt:{visit.pk}",
        f"lab:{order.items.get().pk}",
    }
    Appointment.objects.filter(pk=visit.pk).update(status="no_show")
    lab.cancel_order(order, reason="Wrong patient")
    assert charges.unbilled_for(patient) == []


def test_an_appointment_next_week_is_not_owed_today(desk, patient):  # noqa: F811
    visit = desk.visit()
    later = timezone.now() + timedelta(days=7)
    Appointment.objects.filter(pk=visit.pk).update(start_at=later, end_at=later)
    assert charges.unbilled_for(patient) == []


def test_an_emergency_costs_what_the_doctor_charged_that_night(desk, doctor, patient):  # noqa: F811
    from apps.emergency import services as er
    from apps.emergency.models import EmergencyVisit

    type(doctor).objects.filter(pk=doctor.pk).update(emergency_fee=D("1200"))
    doctor = desk.again(doctor)  # noqa: F811
    visit = EmergencyVisit.objects.create(
        tenant=desk.tenant, branch=desk.branch, patient=patient, number="ER-1", complaint="Pain"
    )
    assert charges.unbilled_for(patient) == [], "nobody has seen them"
    er.see(visit, doctor=doctor)
    type(doctor).objects.filter(pk=doctor.pk).update(emergency_fee=D("9999"))
    assert [c.amount for c in charges.unbilled_for(patient)] == [D("1200.00")]


def test_nothing_is_billed_twice_and_a_thrown_away_draft_frees_it(desk, patient):  # noqa: F811
    desk.test()
    key = charges.unbilled_for(patient)[0].key
    bill = ledger.add_charges(ledger.open_bill(patient, branch=desk.branch), [key])
    assert charges.unbilled_for(patient) == []
    with pytest.raises(ValidationError):
        ledger.add_charges(bill, [key])
    ledger.discard_draft(bill)
    assert [c.key for c in charges.unbilled_for(patient)] == [key]


def test_not_charging_needs_a_reason_and_is_kept(desk, patient):  # noqa: F811
    desk.test()
    key = charges.unbilled_for(patient)[0].key
    with pytest.raises(ValidationError):
        ledger.waive(patient, key, reason=" ")
    ledger.waive(patient, key, reason="Repeat of a spoiled sample", actor=desk.boss)
    assert charges.unbilled_for(patient) == []
    assert patient.waived_charges.get().amount == D("600.00")


def test_the_front_desk_sees_who_has_not_been_billed(desk, patient):  # noqa: F811
    desk.test()
    assert [(row["patient_id"], row["total"]) for row in charges.waiting_to_pay()] == [
        (patient.pk, D("600.00"))
    ]


# ---------------------------------------------------------------- what it costs


@pytest.fixture
def reasons(tenant_a, branch_a):
    with tenant_context(tenant_a):

        def reason(name, most, approval):
            return DiscountReason.objects.create(
                tenant=tenant_a, name=name, code=f"X{most}", max_percent=D(most), needs_approval=approval
            )

        return reason("Staff family", "10", False), reason("Hardship", "50", True)


def test_a_discount_is_shared_out_to_the_last_paisa(desk, reasons):
    bill = desk.bill("333.33", "333.33", "333.34")
    bill = ledger.ask_discount(bill, reason=reasons[0], amount=D("100"), actor=desk.cashier)
    assert [line.discount for line in bill.lines.all()] == [D("33.33"), D("33.33"), D("33.34")]
    assert holds(bill).total == D("900.00")


def test_a_discount_stays_inside_its_reason_and_leaves_protected_prices_alone(desk, reasons):
    bill = desk.bill("1000")
    bill = ledger.add_service(bill, service=desk.service(price="1000", allow_discount=False))
    with pytest.raises(ValidationError, match="10% of 1000"):
        ledger.ask_discount(bill, reason=reasons[0], percent=D("11"), actor=desk.cashier)
    bill = ledger.ask_discount(bill, reason=reasons[0], percent=D("10"), actor=desk.cashier)
    assert holds(bill).total == D("1900.00")


def test_a_big_discount_waits_for_somebody_who_may_give_it(desk, reasons):
    bill = desk.bill("1000")
    bill = ledger.ask_discount(bill, reason=reasons[1], percent=D("40"), actor=desk.cashier)
    assert (bill.discount_state, bill.total) == ("waiting", D("1000.00"))
    with pytest.raises(ValidationError, match="not been approved"):
        desk.pay(bill, "600")
    bill = ledger.decide_discount(bill, approve=True, actor=desk.boss)
    assert bill.total == D("600.00") and bill.discount_approved_by == desk.boss
    # A percentage follows the bill; it was not a promise of 400.
    assert ledger.add_service(bill, service=desk.service(price="500")).total == D("900.00")


def test_tax_is_worked_out_after_the_discount_and_both_ways_round(desk, reasons, tenant_a):
    over = Tax.objects.create(tenant=tenant_a, name="VAT 15", rate=D("15"), is_inclusive=False)
    inside = Tax.objects.create(tenant=tenant_a, name="VAT in", rate=D("15"), is_inclusive=True)
    bill = desk.bill("1000", is_taxable=True, tax=over)
    bill = ledger.add_service(bill, service=desk.service(price="1150", is_taxable=True, tax=inside))
    bill = ledger.ask_discount(bill, reason=reasons[0], percent=D("10"), actor=desk.cashier)
    first, second = bill.lines.order_by("pk")
    assert (first.amount, first.tax) == (D("1035.00"), D("135.00"))
    assert (second.amount, second.tax) == (D("1035.00"), D("135.00"))
    assert holds(bill).tax == D("270.00")


def package(desk, price, *items):
    service = desk.service("Normal delivery", price, kind="package")
    made = Package.objects.create(tenant=desk.tenant, service=service)
    for item in items:
        PackageItem.objects.create(tenant=desk.tenant, package=made, **item)
    return service


def test_a_package_covers_what_it_says_and_no_more(desk):
    dressing = desk.service(price="200")
    deal = package(desk, "5000", {"service": dressing, "max_quantity": 2}, {"kind": "lab", "max_amount": 500})
    desk.test("600")
    bill = ledger.open_bill(desk.who, branch=desk.branch)
    bill = ledger.add_charges(bill, [c.key for c in charges.unbilled_for(desk.who)])
    bill = ledger.add_service(bill, service=dressing, quantity=3)
    assert bill.total == D("1200.00")
    bill = ledger.add_service(bill, service=deal)
    # One dressing over, and 100 of the test over.
    assert holds(bill).total == D("5300.00") and bill.covered == D("900.00")
    with pytest.raises(ValidationError):
        ledger.add_service(bill, service=deal)


# --------------------------------------------------------------- money in and out


def test_money_needs_an_open_counter_and_credit_is_not_money(desk):
    bill = desk.bill("1000")
    with pytest.raises(ValidationError, match="Open your counter"):
        cash.take_payment(bill, [{"mode": desk.modes["cash"], "amount": D("10")}], actor=desk.boss)
    with pytest.raises(ValidationError, match="not a payment"):
        desk.pay(bill, "10", "credit")
    with pytest.raises(ValidationError, match="transaction number"):
        cash.take_payment(bill, [{"mode": desk.modes["mobile"], "amount": D("10")}], actor=desk.cashier)
    with pytest.raises(ValidationError, match="They owe 1000.00"):
        desk.pay(bill, "1000.01")
    assert not Receipt.objects.exists()
    assert Bill.objects.get().is_draft, "a refused payment issues nothing"


def test_part_payments_run_down_the_debt(desk):
    bill = desk.bill("1000")
    desk.pay(bill, "400")
    assert holds(bill).due == D("600.00") and desk.again(bill).number
    desk.pay(bill, "600")
    assert holds(bill).state["label"] == "Settled"
    with pytest.raises(ValidationError, match="owes nothing"):
        desk.pay(bill, "1")


def test_an_issued_bill_is_only_changed_by_a_credit_note(desk):
    bill = ledger.issue(desk.bill("1000", "500"), actor=desk.cashier)
    line = bill.lines.first()
    for change in (
        lambda: ledger.remove_line(line),
        lambda: ledger.add_service(bill, service=desk.service()),
        lambda: ledger.drop_discount(bill),
    ):
        with pytest.raises(ValidationError, match="credit note"):
            change()
    desk.pay(bill, "1500")
    with pytest.raises(ValidationError, match="No more|no more"):
        ledger.credit(bill, {line.pk: D("1001")}, reason="Not done")
    ledger.credit(bill, {line.pk: D("700")}, reason="Not done", actor=desk.boss)
    with pytest.raises(ValidationError, match="no more than 300.00"):
        ledger.credit(bill, {line.pk: D("301")}, reason="Again")
    assert holds(bill).overpaid == D("700.00")


def test_a_refund_takes_three_steps_and_two_people(desk):
    bill = desk.bill("1000")
    desk.pay(bill, "1000")
    with pytest.raises(ValidationError, match="No more than 0.00"):
        cash.ask_refund(bill=bill, amount=1, reason="x", actor=desk.cashier)
    ledger.credit(bill, {bill.lines.get().pk: D("400")}, reason="Not done", actor=desk.boss)
    refund = cash.ask_refund(bill=bill, amount=400, reason="Not done", actor=desk.cashier)
    with pytest.raises(ValidationError, match="No more than 0.00"):
        cash.ask_refund(bill=bill, amount=1, reason="Twice", actor=desk.cashier)
    with pytest.raises(ValidationError, match="not been approved"):
        cash.pay_refund(refund, mode=desk.modes["cash"], actor=desk.cashier)
    with pytest.raises(ValidationError, match="somebody else"):
        cash.decide_refund(refund, approve=True, actor=desk.cashier)
    refund = cash.decide_refund(refund, approve=True, actor=desk.boss)
    cash.pay_refund(refund, mode=desk.modes["cash"], actor=desk.cashier)
    with pytest.raises(ValidationError):
        cash.pay_refund(refund, mode=desk.modes["cash"], actor=desk.cashier)
    assert holds(bill).due == 0
    assert cash.shift_figures(desk.shift)["expected"] == D("1100.00")


def test_a_deposit_is_spent_once(desk, patient):  # noqa: F811
    deposit = cash.take_deposit(
        patient, [{"mode": desk.modes["cash"], "amount": D("1000")}], branch=desk.branch, actor=desk.cashier
    )
    bill = ledger.issue(desk.bill("700"), actor=desk.cashier)
    assert bill.due == D("700.00"), "an ordinary bill does not help itself to a deposit"
    cash.use_deposits(bill, actor=desk.cashier)
    assert holds(bill).due == 0 and desk.again(deposit).left == D("300.00")
    with pytest.raises(ValidationError, match="No more than 300.00"):
        cash.ask_refund(deposit=deposit, amount=301, reason="Going home", actor=desk.cashier)
    cash.ask_refund(deposit=deposit, amount=300, reason="Going home", actor=desk.cashier)
    assert desk.again(deposit).left == 0
    with pytest.raises(ValidationError, match="used already"):
        cash.void_receipt(deposit, reason="Typed wrongly", actor=desk.boss)


def test_a_receipt_is_struck_out_only_while_the_drawer_is_open(desk):
    bill = desk.bill("1000")
    receipt = desk.pay(bill, "1000")
    cash.void_receipt(receipt, reason="Wrong bill", actor=desk.boss)
    assert holds(bill).due == D("1000.00")
    receipt = desk.pay(bill, "1000")
    cash.close_shift(desk.shift, counted=D("1500"))
    with pytest.raises(ValidationError, match="closed and counted"):
        cash.void_receipt(receipt, reason="Wrong bill", actor=desk.boss)


def test_the_drawer_holds_cash_only_and_the_pharmacy_till_is_the_same_drawer(desk, shop):  # noqa: F811
    desk.pay(desk.bill("1000"), "300")
    desk.pay(desk.bill("1000"), "200", "card")
    shop.fill(shop.napa, 100)
    sale = shop.sell(shop.napa, 10, actor=desk.cashier)  # 20.00
    shop.sell(shop.napa, 5, actor=desk.boss)
    from apps.pharmacy import selling

    selling.take_back(
        sale, [(sale.lines.get(), 5, True)], reason="Too many", mode=desk.modes["cash"], actor=desk.cashier
    )
    cash.move_cash(desk.shift, amount=D("-200"), reason="To the bank", actor=desk.cashier)
    figures = cash.shift_figures(desk.shift)
    assert figures["expected"] == D("610.00")  # 500 + 300 + 20 - 10 - 200
    with pytest.raises(ValidationError, match="does not hold"):
        cash.move_cash(desk.shift, amount=D("-611"), reason="To the bank", actor=desk.cashier)


def test_a_short_drawer_needs_a_reason_and_a_second_person(desk):
    with pytest.raises(ValidationError, match="should hold 500.00"):
        cash.close_shift(desk.shift, counted=D("490"))
    assert desk.again(desk.shift).is_open
    shift = cash.close_shift(desk.shift, counted=D("490"), note="Gave change twice", actor=desk.cashier)
    assert shift.difference == D("-10.00")
    with pytest.raises(ValidationError, match="Somebody else"):
        cash.check_shift(shift, actor=desk.cashier)
    assert cash.check_shift(shift, actor=desk.boss).checked_by == desk.boss
    cash.open_shift(user=desk.cashier, branch=desk.branch)
    with pytest.raises(ValidationError, match="already open"):
        cash.open_shift(user=desk.cashier, branch=desk.branch)


def test_a_cancelled_bill_frees_its_charges_and_keeps_its_number(desk, patient):  # noqa: F811
    desk.test()
    rows = charges.unbilled_for(patient)
    bill = ledger.add_charges(ledger.open_bill(patient, branch=desk.branch), [rows[0].key])
    bill = ledger.issue(bill, actor=desk.cashier)
    receipt = desk.pay(bill, "100")
    with pytest.raises(ValidationError, match="Money has been taken"):
        ledger.cancel(bill, reason="Wrong patient", actor=desk.boss)
    cash.void_receipt(receipt, reason="Wrong patient", actor=desk.boss)
    bill = ledger.cancel(bill, reason="Wrong patient", actor=desk.boss)
    assert bill.due == 0 and bill.number
    assert len(charges.unbilled_for(patient)) == 1
    assert not Bill.objects.owing().exists()


def test_giving_up_on_a_debt(desk):
    bill = ledger.issue(desk.bill("1000"), actor=desk.cashier)
    with pytest.raises(ValidationError):
        ledger.write_off(bill, amount=1001, reason="Cannot pay", actor=desk.boss)
    ledger.write_off(bill, amount=1000, reason="Cannot pay", actor=desk.boss)
    assert holds(bill).due == 0
    assert reports.dues()[0] == []


# ------------------------------------------------------------- pharmacy on account


def test_medicines_on_account_need_a_patient_and_stay_out_of_the_till(desk, shop, patient):  # noqa: F811
    from apps.pharmacy import reports as till

    shop.fill(shop.napa, 100)
    with pytest.raises(ValidationError, match="registered patient"):
        shop.sell(shop.napa, 5, mode=desk.modes["credit"])
    shop.sell(shop.napa, 5, patient=patient, mode=desk.modes["credit"])
    book = till.day_book(shop.main, timezone.localdate())
    assert book["on_account"] == D("10.00")
    assert not any(name == str(desk.modes["credit"]) for name in str(book.get("modes", "")).split())


def test_bringing_back_medicines_taken_on_account(desk, shop, patient):  # noqa: F811
    from apps.pharmacy import selling

    shop.fill(shop.napa, 100)
    sale = shop.sell(shop.napa, 20, patient=patient, mode=desk.modes["credit"])
    line = sale.lines.get()
    back = selling.take_back(sale, [(line, 5, True)], reason="Too many", actor=desk.cashier)
    assert back.mode is None, "no cash changes hands"
    bill = ledger.open_bill(patient, branch=desk.branch)
    sold = [c.key for c in charges.unbilled_for(patient) if c.key.startswith("rx:")]
    bill = ledger.add_charges(bill, sold)
    assert bill.total == D("30.00"), "the return comes with the sale"
    bill = ledger.issue(bill, actor=desk.cashier)
    selling.take_back(sale, [(desk.again(line), 5, True)], reason="Feeling better", actor=desk.cashier)
    assert holds(bill).credited == D("10.00")
    assert charges.unbilled_for(patient) == []


# ------------------------------------------------------------------ the ward's bill


@pytest.fixture
def leaving_stay(desk, stay, doctor):  # noqa: F811
    sign(stay, doctor)
    leaving.order_discharge(stay, outcome=Outcome.RECOVERED)
    return ward_bill.finalise_bill(stay)


def test_reopening_the_ward_bill_keeps_the_number_and_the_money(desk, leaving_stay):
    bill = ledger.stay_bill(leaving_stay)
    desk.pay(bill, "700")
    ward_bill.reopen_bill(leaving_stay)
    assert desk.again(bill).is_draft and desk.again(bill).paid == D("700.00")
    ward_bill.add_charge(desk.again(leaving_stay), service=desk.service(price="300"))
    closed = ward_bill.finalise_bill(desk.again(leaving_stay))
    again = ledger.stay_bill(closed)
    assert (again.pk, again.number) == (bill.pk, closed.bill_number)
    assert again.total == closed.bill_total == D("1500.00")
    assert again.due == D("800.00")


def test_letting_somebody_go_owing_leaves_a_debt(desk, leaving_stay):
    ward_bill.clear_bill(leaving_stay, note="Employer will pay, agreed by Dr. Karim", actor=desk.boss)
    leaving.release_patient(desk.again(leaving_stay))
    bill = ledger.stay_bill(leaving_stay)
    assert bill.is_issued and [row.pk for row in reports.dues()[0]] == [bill.pk]


def test_somebody_who_walks_out_is_chased(desk, stay):  # noqa: F811
    leaving.order_discharge(stay, outcome=Outcome.ABSCONDED, note="Bed empty at 6 a.m.")
    leaving.release_patient(stay)
    assert reports.dues()[0][0].admission_id == stay.pk


def test_striking_out_the_payment_holds_them_again(desk, leaving_stay):
    receipt = desk.pay(ledger.stay_bill(leaving_stay), "1200")
    assert desk.again(leaving_stay).bill_cleared_at
    cash.void_receipt(receipt, reason="Card was refused", actor=desk.boss)
    assert desk.again(leaving_stay).bill_cleared_at is None


def test_a_ward_charge_is_not_taken_off_at_the_counter(desk, leaving_stay):
    bill = ledger.stay_bill(leaving_stay)
    with pytest.raises(ValidationError, match="Reopen the bill there"):
        ledger.remove_line(bill.lines.first())
    with pytest.raises(ValidationError):
        ledger.discard_draft(bill)


# -------------------------------------------------------------------- insurers


@pytest.fixture
def cover(desk, patient):  # noqa: F811
    payer = Payer.objects.create(tenant=desk.tenant, name="Green Delta", code="GD", credit_days=30)

    def _cover(**extra):
        for name in ("needs_preauth",):
            if name in extra:
                setattr(payer, name, extra.pop(name))
                payer.save()
        return PatientInsurance.objects.create(
            tenant=desk.tenant,
            patient=patient,
            payer=payer,
            provider="Green Delta",
            policy_no=f"P{PatientInsurance.objects.count()}",
            **extra,
        )

    return _cover


def sent(desk, policy, *prices):
    """A bill of these prices, issued, with its claim on the insurer's desk."""
    bill = desk.bill(*prices)
    claim = claims.open_claim(policy, bill=bill, actor=desk.cashier)
    ledger.issue(bill, actor=desk.cashier)
    return desk.again(bill), claims.submit(claim, actor=desk.boss)


def test_the_bill_splits_between_the_patient_and_the_insurer(desk, cover):
    bill = desk.bill("1000")
    claim = claims.open_claim(cover(copay_percent=D("20")), bill=bill, actor=desk.cashier)
    assert (claim.claimed, desk.again(bill).due) == (D("800.00"), D("200.00"))
    ledger.add_service(bill, service=desk.service(price="500"))
    assert desk.again(claim).claimed == D("1200.00"), "a draft's claim follows the bill"
    assert not Claim.objects.to_send().exists(), "the bill is still being made up"
    desk.pay(bill, "300")
    assert Claim.objects.to_send().get() == claim
    bill = holds(bill)
    assert (bill.due, bill.payer_due) == (0, D("1200.00"))
    assert bill.state["label"] == "Waiting for the insurer"


def test_the_policy_limit_runs_down_and_an_old_policy_pays_nothing(desk, cover):
    policy = cover(coverage_limit=D("1500"))
    sent(desk, policy, "1000")
    bill = desk.bill("1000")
    claim = claims.open_claim(policy, bill=bill)
    assert claim.claimed == D("500.00")
    old = cover(valid_to=timezone.localdate() - timedelta(days=1))
    with pytest.raises(ValidationError, match="not in force"):
        claims.open_claim(old, bill=desk.bill(who=desk.who))


def test_an_insurer_who_must_agree_first_caps_what_is_claimed(desk, cover, stay, doctor):  # noqa: F811
    claim = claims.open_claim(cover(needs_preauth=True), admission=stay, actor=desk.boss)
    claim = claims.ask_preauth(claim, amount=5000, actor=desk.boss)
    with pytest.raises(ValidationError, match="approval number"):
        claims.preauth_answer(claim, agreed=900)
    claims.preauth_answer(claim, agreed=900, reference="GD-44", actor=desk.boss)
    sign(stay, doctor)
    leaving.order_discharge(stay, outcome=Outcome.RECOVERED)
    bill = ledger.stay_bill(ward_bill.finalise_bill(stay))
    claim = desk.again(claim)
    assert (claim.bill_id, claim.claimed, bill.due) == (bill.pk, D("900.00"), D("300.00"))
    with pytest.raises(ValidationError, match="issued before"):
        claims.submit(claim)
    desk.pay(bill, "300")
    claims.submit(claim, reference="C-9")
    with pytest.raises(ValidationError, match="already been sent"):
        ward_bill.reopen_bill(desk.again(stay))


def test_one_cheque_settles_several_claims(desk, cover):
    policy = cover()
    (first, a), (_second, b) = sent(desk, policy, "1000"), sent(desk, policy, "600")
    with pytest.raises(ValidationError, match="they owe 600.00"):
        claims.settle(policy.payer, {b.pk: 601}, mode=desk.modes["card"], reference="CHQ1")
    row = claims.settle(
        policy.payer, {a.pk: 1000, b.pk: 400}, mode=desk.modes["card"], reference="CHQ1", actor=desk.boss
    )
    assert row.amount == D("1400.00")
    assert desk.again(a).status == "settled" and holds(first).payer_due == 0
    assert desk.again(b).balance == D("200.00")
    assert reports.owed_by_payers()[0]["total"] == D("200.00")


def test_what_they_will_not_pay_goes_somewhere(desk, cover):
    bill, claim = sent(desk, cover(), "1000")
    claims.settle(claim.payer, {claim.pk: 700}, mode=desk.modes["cash"])
    with pytest.raises(ValidationError, match="cannot write money off"):
        claims.shortfall(claim, written_off=100, note="Disallowed", actor=desk.cashier)
    claim = claims.shortfall(claim, to_patient=200, written_off=100, note="Disallowed", actor=desk.boss)
    bill = holds(bill)
    assert claim.status == "settled"
    assert (bill.due, bill.payer_due, bill.payer_share) == (D("200.00"), 0, D("800.00"))


def test_a_rejected_claim_comes_back_to_the_patient(desk, cover):
    bill, claim = sent(desk, cover(), "1000")
    assert bill.due == 0
    claims.query(claim, note="Send the report")
    claims.reject(claim, note="Not covered")
    assert holds(bill).due == D("1000.00")


def test_a_credit_note_cannot_undercut_the_claim(desk, cover):
    bill, _claim = sent(desk, cover(), "1000")
    with pytest.raises(ValidationError, match="Change the claim first"):
        ledger.credit(bill, {bill.lines.get().pk: D("100")}, reason="Not done")
    assert holds(bill).credited == 0


# ------------------------------------------------------------------- commission


@pytest.fixture
def rule(desk, doctor):  # noqa: F811
    def _rule(basis, value, **extra):
        return CommissionRule.objects.create(
            tenant=desk.tenant,
            doctor=doctor,
            basis=basis,
            value=D(value),
            valid_from=timezone.localdate() - timedelta(days=9),
            **extra,
        )

    return _rule


def test_a_doctor_is_paid_for_seeing_and_for_sending_once_the_bill_is_paid(desk, rule, doctor):  # noqa: F811
    rule("consultation", "60")
    rule("referral", "10")
    desk.visit("800")
    desk.test("600", doctor=doctor)
    bill = ledger.add_charges(
        ledger.open_bill(desk.who, branch=desk.branch), [c.key for c in charges.unbilled_for(desk.who)]
    )
    desk.pay(bill, "1000")
    sheet = commission.statement(doctor)
    assert (sheet["payable"], sheet["held"]) == (0, D("540.00"))  # 480 + 60
    with pytest.raises(ValidationError, match="nothing to pay"):
        commission.pay(doctor, mode=desk.modes["cash"])
    desk.pay(bill, "400")
    with pytest.raises(ValidationError, match="Look at the list again"):
        commission.pay(doctor, mode=desk.modes["cash"], expected=D("500"))
    payout = commission.pay(doctor, mode=desk.modes["cash"], expected=D("540"), actor=desk.boss)
    assert payout.amount == D("540.00")
    assert commission.statement(doctor)["payable"] == 0


def test_a_rule_about_one_service_wins_and_is_on_the_price_after_discount(
    desk,
    rule,
    doctor,  # noqa: F811
    reasons,
):
    service = desk.service(price="1000")
    rule("consultation", "60")
    rule("service", "20", service=service)
    bill = ledger.add_service(desk.bill("500"), service=service, doctor=doctor)
    bill = ledger.ask_discount(bill, reason=reasons[0], percent=D("10"), actor=desk.cashier)
    ledger.issue(bill, actor=desk.cashier)
    assert [(e.base, e.amount) for e in CommissionEntry.objects.all()] == [(D("900.00"), D("180.00"))]


def test_commission_goes_back_with_the_money(desk, rule, doctor):  # noqa: F811
    rule("service", "10", service=(service := desk.service(price="1000")))
    bill = ledger.add_service(ledger.open_bill(desk.who, branch=desk.branch), service=service, doctor=doctor)
    desk.pay(bill, "1000")
    commission.pay(doctor, mode=desk.modes["cash"])
    ledger.credit(bill, {bill.lines.get().pk: D("500")}, reason="Half done")
    ledger.credit(bill, {bill.lines.get().pk: D("500")}, reason="Not done at all")
    entries = [entry.amount for entry in CommissionEntry.objects.all()]
    assert entries == [D("100.00"), D("-50.00"), D("-50.00")]


# ---------------------------------------------------------------------- reports


def test_the_day_adds_up_however_it_was_paid(desk, shop, cover):  # noqa: F811
    desk.pay(desk.bill("1000"), "1000")
    desk.pay(desk.bill("500"), "500", "card")
    shop.fill(shop.napa, 100)
    shop.sell(shop.napa, 10, actor=desk.cashier)
    cash.take_deposit(
        desk.who, [{"mode": desk.modes["cash"], "amount": D("300")}], branch=desk.branch, actor=desk.cashier
    )
    today = timezone.localdate()
    book = reports.collections(today, today)
    assert book["total"] == {
        "bills": D("1500.00"),
        "deposits": D("300.00"),
        "pharmacy": D("20.00"),
        "refunds": D("0.00"),
        "net": D("1820.00"),
    }
    assert book["billed"] == D("1500.00") and book["people"][0]["taken"] == D("1800.00")
    assert reports.collections(today - timedelta(days=2), today - timedelta(days=1))["total"]["net"] == 0


def test_debts_are_aged_from_the_day_of_the_bill(desk):
    bill = ledger.issue(desk.bill("1000"), actor=desk.cashier)
    Bill.objects.filter(pk=bill.pk).update(issued_at=timezone.now() - timedelta(days=45))
    _rows, ages = reports.dues()
    assert [age["amount"] for age in ages] == [0, D("1000.00"), 0, 0]


def test_another_hospital_sees_none_of_it(desk, tenant_b):
    desk.pay(desk.bill("1000"), "1000")
    with tenant_context(tenant_b):
        assert not Bill.objects.exists() and not Receipt.objects.exists() and not CashShift.objects.exists()


# ---------------------------------------------------------------------- screens


PAGES = [
    "home", "bills", "receipts", "refunds", "credit_notes", "claims", "settlements",
    "my_shift", "shifts", "collections", "collections_print", "dues", "commissions", "packages", "package_add",
]  # fmt: skip


def test_every_billing_screen_opens(client, desk, cover, rule, doctor, reasons):  # noqa: F811
    rule("service", "10", service=(service := desk.service(price="1000")))
    package(desk, "5000", {"kind": "lab"})
    ledger.add_service(desk.bill("500"), service=service, doctor=doctor)
    draft = Bill.objects.get()
    client.force_login(desk.boss)
    assert client.get(reverse("billing:bill", args=[draft.pk])).status_code == 200
    bill, claim = sent(desk, cover(copay_percent=D("50")))
    receipt = desk.pay(bill, "1250")
    line = bill.lines.first()
    ledger.credit(bill, {line.pk: D("10")}, reason="Less")
    refund = cash.ask_refund(bill=bill, amount=10, reason="Less", actor=desk.cashier)
    claims.settle(claim.payer, {claim.pk: claim.balance}, mode=desk.modes["cash"], actor=desk.boss)
    payout = commission.pay(doctor, mode=desk.modes["cash"], actor=desk.boss)
    second = ledger.issue(desk.bill("100"), actor=desk.boss)
    for name in PAGES:
        assert client.get(reverse(f"billing:{name}")).status_code == 200, name
    for name in ("bills", "receipts", "refunds", "credit_notes", "claims", "shifts"):
        table = client.get(reverse(f"billing:{name}_data"), {"draw": 1, "length": 10})
        assert table.json()["data"], name
        assert client.get(reverse(f"billing:{name}_data"), {"export": "csv"}).status_code == 200, name
    for name, thing in (
        ("account", desk.who),
        ("statement", desk.who),
        ("bill", bill),
        ("bill", second),
        ("bill_print", bill),
        ("receipt", receipt),
        ("receipt_print", receipt),
        ("refund", refund),
        ("refund_print", refund),
        ("credit_note_print", bill.credit_notes.get()),
        ("claim", claim),
        ("claim_print", claim),
        ("settlement_add", claim.payer),
        ("shift", desk.shift),
        ("shift_print", desk.shift),
        ("commission", doctor),
        ("payout_print", payout),
        ("package_edit", Package.objects.get()),
    ):
        assert client.get(reverse(f"billing:{name}", args=[thing.pk])).status_code == 200, name


def test_the_cashier_bills_and_takes_split_money_through_the_screens(
    signed_in_as,  # noqa: F811
    desk,
    patient,  # noqa: F811
):
    desk.visit("800")
    desk.test("600")
    client = signed_in_as("Cashier")
    account = reverse("billing:account", args=[patient.pk])
    page = client.get(account)
    assert page.status_code == 200 and b"CBC" in page.content
    keys = [c.key for c in charges.unbilled_for(patient)]
    made = client.post(account, {"action": "bill", "charge": keys})
    bill = Bill.objects.get()
    assert made["Location"] == reverse("billing:bill", args=[bill.pk])
    pay = {
        "action": "pay",
        "line-TOTAL_FORMS": 2,
        "line-INITIAL_FORMS": 0,
        "line-0-mode": desk.modes["cash"].pk,
        "line-0-amount": "1000",
        "line-1-mode": desk.modes["mobile"].pk,
        "line-1-amount": "400",
        "line-1-reference": "",
    }
    refused = client.post(made["Location"], pay)
    assert refused.status_code == 400 and not Receipt.objects.exists(), "the counter is not open"
    client.post(reverse("billing:my_shift"), {"opening_cash": "0"})
    refused = client.post(made["Location"], pay)
    assert b"needs a transaction number" in refused.content and b"1000" in refused.content
    done = client.post(made["Location"], {**pay, "line-1-reference": "BK12"})
    receipt = Receipt.objects.get()
    assert done["Location"] == reverse("billing:receipt", args=[receipt.pk])
    assert receipt.parts.count() == 2 and holds(bill).due == 0


@pytest.mark.parametrize(
    ("role", "action"),
    [
        ("Cashier", "approve"),
        ("Cashier", "cancel"),
        ("Cashier", "credit"),
        ("Cashier", "write_off"),
        ("Receptionist", "approve"),
    ],
)
def test_the_counter_cannot_approve_cancel_or_credit(signed_in_as, desk, role, action):  # noqa: F811
    bill = ledger.issue(desk.bill("1000"), actor=desk.boss)
    client = signed_in_as(role)
    url = reverse("billing:bill", args=[bill.pk])
    assert client.get(url).status_code == 200
    assert client.post(url, {"action": action, "reason": "x", "amount": "5"}).status_code == 403
    assert holds(bill).due == D("1000.00")


def test_a_nurse_sees_no_money(signed_in_as, desk):  # noqa: F811
    client = signed_in_as("Nurse")
    for name in ("home", "bills", "bills_data", "receipts_data", "collections", "dues", "commissions"):
        assert client.get(reverse(f"billing:{name}")).status_code == 403, name


def test_a_cashier_sees_their_own_counter_and_no_other(signed_in_as, desk):  # noqa: F811
    client = signed_in_as("Cashier")
    assert client.get(reverse("billing:shift", args=[desk.shift.pk])).status_code == 403
    assert client.get(reverse("billing:shift_print", args=[desk.shift.pk])).status_code == 403
    assert client.get(reverse("billing:shifts_data"), {"draw": 1}).json()["data"] == []


def test_the_accountant_runs_the_other_half(signed_in_as, desk, reasons):  # noqa: F811
    bill = ledger.ask_discount(desk.bill("1000"), reason=reasons[1], percent=D("50"), actor=desk.cashier)
    client = signed_in_as("Accountant")
    url = reverse("billing:bill", args=[bill.pk])
    assert b"has to be approved" in client.get(url).content
    client.post(url, {"action": "approve"})
    client.post(url, {"action": "issue"})
    assert holds(bill).due == D("500.00")
    bad = client.post(url, {"action": "credit", f"credit-{bill.lines.get().pk}": "abc", "reason": "x"})
    assert bad.status_code == 400 and b"is not an amount" in bad.content
    client.post(url, {"action": "credit", f"credit-{bill.lines.get().pk}": "100", "reason": "Less"})
    assert holds(bill).due == D("400.00")
    client.post(url, {"action": "due_note", "note": "Will pay on Friday", "promised_on": ""})
    assert b"Will pay on Friday" in client.get(reverse("billing:dues")).content


def test_a_package_and_a_settlement_through_their_forms(client, desk, cover):
    client.force_login(desk.boss)
    service = desk.service("Delivery", "5000", kind="package")
    lines = {"line-TOTAL_FORMS": 1, "line-INITIAL_FORMS": 0, "line-0-kind": "", "line-0-max_amount": ""}
    add = reverse("billing:package_add")
    both = client.post(add, {"service": service.pk, "is_active": "on", **lines})
    assert both.status_code == 400
    client.post(add, {"service": service.pk, "is_active": "on", **lines, "line-0-kind": "bed"})
    made = Package.objects.get()
    assert made.items.get().kind == "bed"
    edit = reverse("billing:package_edit", args=[made.pk])
    client.post(edit, {"service": service.pk, "is_active": "on", **lines, "line-0-kind": "lab"})
    assert made.items.get().kind == "lab"

    _bill, claim = sent(desk, cover(), "1000")
    pay = reverse("billing:settlement_add", args=[claim.payer_id])
    data = {"mode": desk.modes["cash"].pk, "received_on": timezone.localdate().isoformat()}
    wrong = client.post(pay, {**data, f"claim-{claim.pk}": "1200"})
    assert wrong.status_code == 400 and b"1200" in wrong.content
    client.post(pay, {**data, f"claim-{claim.pk}": "1000"})
    assert Claim.objects.get().status == "settled"


def test_the_screen_asks_only_for_what_the_deposit_does_not_cover(client, desk, leaving_stay):
    cash.take_deposit(
        desk.who,
        [{"mode": desk.modes["cash"], "amount": D("500")}],
        branch=desk.branch,
        admission=leaving_stay,
        actor=desk.cashier,
    )
    bill = ledger.add_service(ledger.stay_bill(leaving_stay), service=desk.service(price="300"))
    client.force_login(desk.cashier)
    desk.cashier.is_superuser = True
    desk.cashier.save()
    page = client.get(reverse("billing:bill", args=[bill.pk]))
    assert page.context["parts"].forms[0].initial["amount"] == D("1000.00")  # 1,500 less 500
    # The bed and the nursing came from the ward; only the extra can be taken off here.
    assert page.content.count(b'aria-label="Take off') == 1
    desk.pay(bill, "1000")
    assert holds(bill).due == 0


def test_merging_a_patient_brings_their_account(desk, tenant_a, branch_a, admin_a):
    from apps.patients.services import merge_patients

    other = make_patient(tenant_a, branch_a, "Rahima Khatoon")
    desk.pay(desk.bill("1000", who=other), "400")
    merge_patients(keep=desk.who, merge=other, actor=admin_a, reason="Same person")
    assert desk.who.bills.count() == 1 and desk.who.receipts.count() == 1
    assert not BillLine.objects.filter(bill__patient=other).exists()


def test_refund_rows_are_numbered_and_found(client, desk):
    bill = desk.bill("1000")
    receipt = desk.pay(bill, "1000")
    client.force_login(desk.boss)
    found = client.get(reverse("core:omnisearch"), {"q": receipt.number}).json()
    assert any(group["items"] for group in found["groups"])
    assert not Refund.objects.exists()
