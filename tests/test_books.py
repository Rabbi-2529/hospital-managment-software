"""The books: every document posts a balanced entry, and the reports agree with each other."""

from datetime import date
from decimal import Decimal as D

from django.urls import reverse
from django.utils import timezone

import pytest

from apps.accounting import chart, posting, reports
from apps.accounting.models import Account, EntryKind, JournalEntry, JournalLine, MoneyEntry
from apps.billing import cash, ledger
from apps.core.tenancy import tenant_context
from apps.hrm import payroll
from apps.masters.models import PaymentMode
from apps.reports import kit
from apps.reports.periods import Period

from .test_billing import desk  # noqa: F401
from .test_hrm import MONTH, hr  # noqa: F401
from .test_ipd import doctor, patient, signed_in_as  # noqa: F401
from .test_pharmacy import shop  # noqa: F401

pytestmark = pytest.mark.django_db


def held(key):
    """What the system account `key` stands at now."""
    account = Account.objects.filter(system_key=key).first()
    if account is None:
        return D(0)
    debit, credit = reports.totals(accounts=[account]).get(account.pk, (D(0), D(0)))
    return reports.balance(account, debit, credit)


def in_mode(mode):
    account = Account.objects.filter(mode=mode).first()
    debit, credit = reports.totals(accounts=[account]).get(account.pk, (D(0), D(0)))
    return debit - credit


def balanced():
    lines = JournalLine.objects.all()
    debits = sum((line.debit for line in lines), D(0))
    assert debits == sum((line.credit for line in lines), D(0))
    assert not reports.unbalanced_entries().exists()
    return debits


def sheet(key, start=None, end=None):
    today = timezone.localdate()
    return kit.REPORTS[key].run(kit.Filters(Period(start or today.replace(day=1), end or today)))


def test_a_bill_is_owed_and_a_payment_pays_it(desk):  # noqa: F811
    with tenant_context(desk.tenant):
        bill = ledger.issue(desk.bill("1000", "500"), actor=desk.cashier)
        assert held("patients_owe") == D("1500") and held("services") == D("1500")
        receipt = desk.pay(bill, "600", mode="mobile")
        assert held("patients_owe") == D("900") and in_mode(desk.modes["mobile"]) == D("600")
        balanced()

        cash.void_receipt(receipt, reason="Wrong patient", actor=desk.boss)
        assert held("patients_owe") == D("1500") and in_mode(desk.modes["mobile"]) == D("0")
        ledger.cancel(desk.again(bill), reason="Opened twice", actor=desk.boss)
        assert held("patients_owe") == 0 and held("services") == 0
        balanced()


def test_a_deposit_is_held_until_a_bill_uses_it(desk):  # noqa: F811
    with tenant_context(desk.tenant):
        parts = [{"mode": desk.modes["cash"], "amount": D("2000")}]
        cash.take_deposit(desk.who, parts, branch=desk.branch, actor=desk.cashier)
        assert held("deposits") == D("2000")
        bill = ledger.issue(desk.bill("1200"), actor=desk.cashier)
        cash.use_deposits(desk.again(bill), actor=desk.cashier)
        assert held("deposits") == D("800") and held("patients_owe") == 0
        balanced()


def test_a_shop_sale_brings_money_in_and_takes_stock_out_at_its_cost(shop):  # noqa: F811
    with tenant_context(shop.tenant):
        shop.fill(shop.napa, 100, price="2.00", cost="1.20")
        assert held("medicine_stock") == D("120.00") and held("opening") == D("120.00")
        shop.sell(shop.napa, 10)
        assert held("medicines") == D("20.00") and in_mode(shop.cash) == D("20.00")
        assert held("cogs") == D("12.00") and held("medicine_stock") == D("108.00")
        balanced()


def test_a_sale_on_a_patients_bill_is_the_bills_to_post(shop, desk):  # noqa: F811
    from apps.ipd.models import Admission  # noqa: F401

    with tenant_context(shop.tenant):
        shop.fill(shop.napa, 50, price="3.00", cost="1.00")
        credit = PaymentMode.objects.get(kind="credit")
        shop.sell(shop.napa, 5, mode=credit, patient=desk.who)
        assert held("medicines") == 0 and held("cogs") == D("5.00")
        balanced()


def test_expenses_moves_and_the_reports_agree(client, desk, admin_a):  # noqa: F811
    with tenant_context(desk.tenant):
        chart.ensure_chart()
        rent = Account.objects.get(name="Rent")
        bill = ledger.issue(desk.bill("5000"), actor=desk.cashier)
        desk.pay(bill, "5000")
    client.force_login(admin_a)
    went = client.post(
        reverse("accounting:money_add"),
        {
            "date": timezone.localdate().isoformat(),
            "account": rent.pk,
            "mode": desk.modes["cash"].pk,
            "amount": "1200",
        },
    )
    assert went.status_code == 302
    went = client.post(
        reverse("accounting:move_add"),
        {
            "kind": "transfer",
            "date": timezone.localdate().isoformat(),
            "from_mode": desk.modes["cash"].pk,
            "to_mode": desk.modes["card"].pk,
            "amount": "3000",
        },
    )
    assert went.status_code == 302
    with tenant_context(desk.tenant):
        entry = MoneyEntry.objects.get()
        assert entry.kind == EntryKind.EXPENSE and entry.number.startswith("EXP")
        assert in_mode(desk.modes["cash"]) == D("800") and in_mode(desk.modes["card"]) == D("3000")
        balanced()

        profit = sheet("books_profit")
        assert {str(k): v for k, v in profit.headlines}["Profit"] == D("3800")
        trial = sheet("books_trial")
        assert trial.total["debit"] == trial.total["credit"]
        position = sheet("books_position")
        figures = [v for _label, v in position.headlines]
        assert figures[0] == figures[1] == D("3800")
        money = sheet("books_money")
        assert money.total["closing"] == D("3800")

    for name in ("home", "chart", "journal", "money", "moves"):
        assert client.get(reverse(f"accounting:{name}")).status_code == 200
    assert client.get(reverse("accounting:account", args=[rent.pk])).status_code == 200


def test_an_entry_by_hand_has_to_balance(desk):  # noqa: F811
    with tenant_context(desk.tenant):
        chart.ensure_chart()
        bank = Account.objects.get(mode__kind="bank")
        capital = Account.objects.get(system_key="capital")
        with pytest.raises(posting.JournalError, match="have to be the same"):
            posting.post_by_hand(
                day=date.today(), memo="Owner's money", lines=[(bank, 100, 0), (capital, 0, 90)]
            )
        entry = posting.post_by_hand(
            day=date.today(), memo="Owner's money", lines=[(bank, 100, 0), (capital, 0, 100)]
        )
        assert entry.number.startswith("JV") and entry.is_manual
        assert held("capital") == D("100")


def test_the_books_can_be_made_afresh_and_come_out_the_same(desk, shop):  # noqa: F811
    with tenant_context(desk.tenant):
        bill = ledger.issue(desk.bill("700"), actor=desk.cashier)
        desk.pay(bill, "300", mode="card")
        shop.fill(shop.ace, 20, price="5.00", cost="2.00")
        shop.sell(shop.ace, 4)
        chart.ensure_chart()
        posting.post_by_hand(
            day=date.today(),
            memo="Fixing",
            lines=[
                (Account.objects.get(system_key="capital"), 0, 50),
                (Account.objects.get(mode=shop.cash), 50, 0),
            ],
        )
        before = {a.code: v for a, v in reports.balances()}
        JournalEntry.objects.exclude(source_type="").delete()
        posting.rebuild(desk.tenant)
        assert {a.code: v for a, v in reports.balances()} == before
        assert JournalEntry.objects.filter(source_type="").count() == 1


def test_salaries_paid_post_the_expense(hr):  # noqa: F811
    with tenant_context(hr.tenant):
        who = hr.hire(basic="20000")
        hr.present(who)
        run = hr.run()
        run = payroll.approve_run(run, actor=hr.boss)
        payroll.pay(
            run, slips=[s.pk for s in run.slips.all()], mode=hr.cash, paid_on=date(2025, 12, 1), actor=hr.boss
        )
        assert held("salaries") == D("33000") and in_mode(hr.cash) == D("-33000")
        balanced()


def test_a_plan_without_the_books_posts_nothing(desk):  # noqa: F811
    from apps.subscriptions.models import Plan

    desk.tenant.plan = Plan.objects.create(name="Clinic", slug="clinic-only", modules=["billing", "opd"])
    desk.tenant.save(update_fields=["plan"])
    with tenant_context(desk.tenant):
        ledger.issue(desk.bill("1000"), actor=desk.cashier)
        assert not JournalEntry.objects.exists()


def test_the_command_makes_the_books(desk):  # noqa: F811
    from io import StringIO

    from django.core.management import call_command

    with tenant_context(desk.tenant):
        ledger.issue(desk.bill("400"), actor=desk.cashier)
        JournalEntry.objects.all().delete()
    out = StringIO()
    call_command("rebuild_books", "--tenant", desk.tenant.slug, stdout=out)
    assert "1 entries" in out.getvalue()
    with tenant_context(desk.tenant):
        assert held("patients_owe") == D("400")
