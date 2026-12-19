"""The storeroom, requisitions, stock counts and the asset register."""

from datetime import date, timedelta
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

import pytest

from apps.core.tenancy import tenant_context
from apps.inventory import assets, stock
from apps.inventory.models import (
    Asset,
    AssetCategory,
    Item,
    ItemCategory,
    ItemLevel,
    ItemMove,
    Requisition,
    ServiceContract,
    Storeroom,
)
from apps.masters.models import Department
from apps.pharmacy.models import Supplier

from .test_ipd import signed_in_as  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def store(tenant_a, branch_a, admin_a):
    with tenant_context(tenant_a):
        stock.ensure_default_storeroom(tenant_a, branch_a)
        assets.ensure_default_asset_categories(tenant_a)

        class Store:
            tenant, branch, boss = tenant_a, branch_a, admin_a
            main = Storeroom.objects.get()
            annex = Storeroom.objects.create(tenant=tenant_a, branch=branch_a, name="Old annex", code="ANX")
            ward = Department.objects.create(tenant=tenant_a, branch=branch_a, name="Ward 3", code="W3")
            nurse = get_user_model().objects.create_user(
                email="sister@alpha.test", password="x-pass-12345", full_name="Sister", tenant=tenant_a
            )
            supplier = Supplier.objects.create(tenant=tenant_a, name="Paper House")

            @staticmethod
            def item(name="Gloves", units=0, cost="5", **extra):
                item = Item.objects.create(
                    tenant=tenant_a,
                    name=name,
                    code=f"I{Item.objects.count()}",
                    category=ItemCategory.objects.first(),
                    **extra,
                )
                if units:
                    stock.add_opening_stock(Store.main, item=item, units=units, unit_cost=D(cost))
                return item

            @staticmethod
            def held(item, where=None):
                row = ItemLevel.objects.filter(store=where or Store.main, item=item).first()
                return row.quantity if row else 0

            @staticmethod
            def ask(item, units, **extra):
                return stock.ask(
                    store=Store.main,
                    department=Store.ward,
                    lines=[(item, units)],
                    actor=Store.nurse,
                    **extra,
                )

            @staticmethod
            def asset(**extra):
                extra = {"cost": D("60000"), "bought_on": date(2024, 1, 31), "life_years": 5, **extra}
                return assets.register_asset(
                    Asset(
                        tenant=tenant_a,
                        branch=branch_a,
                        category=extra.pop("category", AssetCategory.objects.first()),
                        name="Monitor",
                        department=Store.ward,
                        **extra,
                    ),
                    actor=admin_a,
                )

        yield Store
        # Whatever a test did, every shelf is the sum of its ledger.
        for level in ItemLevel.objects.all():
            moves = ItemMove.objects.filter(store=level.store, item=level.item)
            assert level.quantity == sum(move.quantity for move in moves)


# ----------------------------------------------------------------------- stock


def test_a_delivery_moves_the_average_cost_and_is_entered_once(store):
    gloves = store.item(units=100, cost="5")
    lines = [{"item": gloves, "quantity": 100, "amount": D("700")}]
    stock.receive(store.main, lines, supplier=store.supplier, challan_no="C-1")
    level = ItemLevel.objects.get(item=gloves)
    assert (level.quantity, level.unit_cost) == (200, D("6.0000"))
    with pytest.raises(ValidationError, match="already entered"):
        stock.receive(store.main, lines, supplier=store.supplier, challan_no="c-1")
    assert store.held(gloves) == 200


def test_the_shelf_never_goes_below_nothing(store):
    gloves = store.item(units=5)
    with pytest.raises(ValidationError, match="Only 5"):
        stock.correct(store.main, item=gloves, kind="damaged", units=6, note="Wet")
    with pytest.raises(ValidationError, match="Write what happened"):
        stock.correct(store.main, item=gloves, kind="damaged", units=1, note="")
    stock.correct(store.main, item=gloves, kind="damaged", units=5, note="Wet")
    assert store.held(gloves) == 0


def test_moving_between_storerooms_keeps_what_it_cost(store):
    gloves = store.item(units=50, cost="4")
    stock.transfer(from_store=store.main, to_store=store.annex, item=gloves, units=20)
    assert (store.held(gloves), store.held(gloves, store.annex)) == (30, 20)
    assert ItemLevel.objects.get(store=store.annex).unit_cost == D("4.0000")


def test_running_low_is_at_the_minimum_and_only_where_there_is_one(store):
    gloves, _paper = store.item(units=10), store.item("Paper", units=1)
    ItemLevel.objects.filter(item=gloves).update(min_level=10)
    assert [level.item for level in stock.low_stock(store.main)] == [gloves]


# ---------------------------------------------------------------- requisitions


def test_asked_approved_and_handed_over_in_two_goes(store):
    gloves = store.item(units=30, cost="5")
    row = store.ask(gloves, 50)
    line = row.lines.get()
    with pytest.raises(ValidationError, match="somebody else"):
        stock.decide(row, actor=store.nurse)
    with pytest.raises(ValidationError, match="nothing to give out"):
        stock.issue(row, quantities={line.pk: 1}, received_by_name="Ayesha")
    with pytest.raises(ValidationError, match="cannot approve more"):
        stock.decide(row, quantities={line.pk: 51}, actor=store.boss)
    row = stock.decide(row, quantities={line.pk: 40}, actor=store.boss)
    with pytest.raises(ValidationError, match="Only 30"):
        stock.issue(row, quantities={line.pk: 40}, received_by_name="Ayesha")
    stock.issue(row, quantities={line.pk: 30}, received_by_name="Ayesha", actor=store.boss)
    row.refresh_from_db()
    assert (row.status, store.held(gloves)) == ("part", 0)
    stock.add_opening_stock(store.main, item=gloves, units=20, unit_cost=5)
    with pytest.raises(ValidationError, match="Only 10"):
        stock.issue(row, quantities={line.pk: 11}, received_by_name="Ayesha")
    stock.issue(row, quantities={line.pk: 10}, received_by_name="Ayesha", actor=store.boss)
    row.refresh_from_db()
    assert (row.status, store.held(gloves)) == ("closed", 10)

    today = timezone.localdate()
    stock.correct(store.main, item=gloves, kind="returned", units=5, note="Not needed", department=store.ward)
    table, total = stock.used_by_department(store.main, today, today)
    assert [(r["department"], r["items"][0]["units"]) for r in table] == [(store.ward, 35)]
    assert total == D("175.00")


def test_a_refusal_says_why_and_nothing_moves(store):
    gloves = store.item(units=30)
    row = store.ask(gloves, 5)
    with pytest.raises(ValidationError):
        stock.decide(row, approve=False, actor=store.boss)
    stock.decide(row, approve=False, note="You had ten yesterday", actor=store.boss)
    with pytest.raises(ValidationError):
        stock.withdraw(row)
    assert store.held(gloves) == 30


def test_what_is_not_coming_stops_waiting(store):
    gloves = store.item(units=5)
    row = stock.decide(store.ask(gloves, 9), actor=store.boss)
    stock.issue(row, quantities={row.lines.get().pk: 5}, received_by_name="Ayesha")
    assert Requisition.objects.to_issue().count() == 1
    stock.close_short(row, note="Supplier has stopped making them")
    assert Requisition.objects.to_issue().count() == 0


# ----------------------------------------------------------------- stock counts


def test_a_count_corrects_the_shelf_by_what_it_was_out_when_counted(store):
    gloves, paper = store.item(units=30), store.item("Paper", units=10)
    count = stock.start_count(store.main)
    with pytest.raises(ValidationError, match="already going on"):
        stock.start_count(store.main)
    with pytest.raises(ValidationError, match="Nothing has been counted"):
        stock.close_count(count)
    line = count.lines.get(item=gloves)
    stock.record_count(count, figures={line.pk: (28, "")})
    # Ten are handed out between counting the shelf and closing the count.
    stock.correct(store.main, item=gloves, kind="damaged", units=10, note="Burst")
    with pytest.raises(ValidationError, match="out by -2"):
        stock.close_count(count)
    stock.record_count(count, figures={line.pk: (28, "Not written down")})
    stock.close_count(count, actor=store.boss)
    assert (store.held(gloves), store.held(paper)) == (18, 10), "what was not counted is left alone"
    with pytest.raises(ValidationError, match="closed"):
        stock.record_count(count, figures={line.pk: (1, "x")})


# ---------------------------------------------------------------------- assets


def test_an_asset_loses_its_value_evenly_down_to_scrap(store):
    asset = store.asset(salvage=D("12000"))
    assert asset.number
    assert assets.value_on(asset, date(2024, 1, 31)) == D("60000.00")
    assert assets.value_on(asset, date(2025, 1, 31)) == D("50400.00")
    assert assets.value_on(asset, date(2024, 2, 29)) == D("59200.00"), "a short month is a month"
    assert assets.value_on(asset, date(2040, 1, 1)) == D("12000.00")
    rows = assets.schedule(asset)
    assert len(rows) == 5


def test_a_share_each_year_never_reaches_nothing(store):
    asset = store.asset(method="reducing", rate=D("20"))
    assert assets.value_on(asset, date(2025, 1, 31)) == D("48000.00")
    assert assets.value_on(asset, date(2026, 1, 31)) == D("38400.00")
    assert assets.value_on(store.asset(method="none"), date(2040, 1, 1)) == D("60000.00")


def test_getting_rid_of_it_is_the_end_of_it(store):
    asset = store.asset()
    with pytest.raises(ValidationError, match="before it was bought"):
        assets.dispose(asset, how="Sold", on=date(2023, 1, 1))
    asset = assets.dispose(asset, how="Sold to a clinic", sold_for=50000, on=date(2025, 1, 31))
    assert assets.gain_on_disposal(asset) == D("2000.00")
    assert assets.value_on(asset) == 0
    with pytest.raises(ValidationError, match="disposed of"):
        assets.move_asset(asset, place="Store")
    with pytest.raises(ValidationError, match="disposed of"):
        assets.report_job(asset, kind="breakdown", problem="Dead")


def test_a_broken_machine_is_out_of_use_until_every_fault_is_mended(store):
    category = AssetCategory.objects.create(
        tenant=store.tenant, name="Ventilator", code="VENT", life_years=7, service_every_months=6
    )
    asset = store.asset(category=category)
    assert asset.service_due_on == timezone.localdate(), "an old machine is due now, not in 2024"
    first = assets.report_job(asset, kind="breakdown", problem="No power", stops_use=True)
    second = assets.report_job(asset, kind="breakdown", problem="Cracked screen", stops_use=True)
    assets.finish_job(first, work_done="New fuse", done_by_name="Rafiq", cost=200)
    asset.refresh_from_db()
    assert asset.status == "broken"
    assert [a.pk for a in assets.needs_attention()["broken"]] == [asset.pk]
    assets.finish_job(second, work_done="New screen", done_by_name="Rafiq")
    service = assets.report_job(asset, kind="service", problem="Six monthly")
    assets.finish_job(service, work_done="Serviced", done_by_name="Rafiq")
    asset.refresh_from_db()
    assert asset.status == "in_use"
    assert asset.service_due_on == assets.add_months(timezone.localdate(), 6)


def test_cover_about_to_run_out_is_shown_before_it_does(store):
    soon = timezone.localdate() + timedelta(days=10)
    asset = store.asset(warranty_until=soon)
    store.asset(warranty_until=timezone.localdate() + timedelta(days=400))
    ServiceContract.objects.create(
        tenant=store.tenant,
        supplier=store.supplier,
        contract_no="AMC-1",
        starts_on=date(2024, 1, 1),
        ends_on=soon,
        cost=1000,
    ).assets.add(asset)
    found = assets.needs_attention()
    assert [a.pk for a in found["warranties"]] == [asset.pk] and len(found["contracts"]) == 1


# --------------------------------------------------------------------- screens


def test_every_store_screen_opens(client, store):
    gloves = store.item(units=20, barcode="89001")
    stock.receive(store.main, [{"item": gloves, "quantity": 5, "amount": D("20")}], supplier=store.supplier)
    row = stock.decide(store.ask(gloves, 5), actor=store.boss)
    note = stock.issue(row, quantities={row.lines.get().pk: 5}, received_by_name="Ayesha", actor=store.boss)
    count = stock.start_count(store.main)
    asset = store.asset()
    assets.report_job(asset, kind="breakdown", problem="No power", stops_use=True)
    contract = ServiceContract.objects.create(
        tenant=store.tenant,
        supplier=store.supplier,
        contract_no="AMC-1",
        starts_on=date(2024, 1, 1),
        ends_on=timezone.localdate(),
        cost=1,
    )
    client.force_login(store.boss)
    for name in (
        "home", "stock", "opening", "receipts", "receipt_add", "requisitions", "requisition_add", "counts",
        "use_report", "assets", "asset_add", "register", "jobs", "contracts", "contract_add",
    ):  # fmt: skip
        assert client.get(reverse(f"inventory:{name}")).status_code == 200, name
    for name in ("stock", "receipts", "requisitions", "assets"):
        answer = client.get(reverse(f"inventory:{name}_data"), {"draw": 1, "length": 10})
        assert answer.json()["data"], name
    from apps.inventory.models import ItemReceipt

    for name, thing in (
        ("card", gloves),
        ("item_labels", gloves),
        ("receipt", ItemReceipt.objects.get()),
        ("requisition", row),
        ("issue_print", note),
        ("count", count),
        ("count_sheet", count),
        ("asset", asset),
        ("asset_edit", asset),
        ("asset_tag", asset),
        ("contract", contract),
    ):
        assert client.get(reverse(f"inventory:{name}", args=[thing.pk])).status_code == 200, name
    for slug in ("storerooms", "item-categories", "items", "asset-categories"):
        assert client.get(reverse("masters:list", args=[slug])).status_code == 200, slug
        assert client.get(reverse("masters:add", args=[slug])).status_code == 200, slug


def test_a_nurse_asks_and_the_storekeeper_approves_and_hands_over(signed_in_as, store):  # noqa: F811
    gloves = store.item(units=20)
    client = signed_in_as("Nurse")
    form = {
        "department": store.ward.pk,
        "line-TOTAL_FORMS": 1,
        "line-INITIAL_FORMS": 0,
        "line-0-item": gloves.pk,
        "line-0-quantity": 4,
    }
    assert client.get(reverse("inventory:requisition_add")).status_code == 200
    client.post(reverse("inventory:requisition_add"), form)
    row = Requisition.objects.get()
    url, line = reverse("inventory:requisition", args=[row.pk]), row.lines.get()
    assert client.post(url, {"action": "approve", f"line-{line.pk}": 4}).status_code == 403
    assert client.get(reverse("inventory:stock")).status_code == 403
    assert client.get(reverse("inventory:assets")).status_code == 403

    client = signed_in_as("Inventory Manager")
    client.post(url, {"action": "approve", f"line-{line.pk}": 3})
    client.post(url, {"action": "issue", f"line-{line.pk}": 3, "received_by_name": "Ayesha"})
    row.refresh_from_db()
    assert (row.status, store.held(gloves)) == ("closed", 17)


def test_a_nurse_reports_a_broken_machine_without_seeing_what_it_cost(signed_in_as, store):  # noqa: F811
    asset = store.asset()
    client = signed_in_as("Nurse")
    url = reverse("inventory:jobs")
    page = client.get(url)
    assert b"Monitor" in page.content and asset.get_absolute_url().encode() not in page.content
    empty = client.post(url, {"asset": asset.pk, "kind": "breakdown", "problem": ""})
    assert empty.status_code == 400 and not asset.jobs.exists()
    client.post(url, {"asset": asset.pk, "kind": "breakdown", "problem": "No power", "stops_use": "on"})
    asset.refresh_from_db()
    assert asset.status == "broken" and asset.jobs.get().reported_by.email.startswith("nurse")
    assert asset.get_absolute_url().encode() not in client.get(url).content
    assert client.get(asset.get_absolute_url()).status_code == 403


def test_an_asset_through_the_form(client, store):
    client.force_login(store.boss)
    data = {
        "branch": store.branch.pk,
        "category": AssetCategory.objects.first().pk,
        "name": "Autoclave",
        "bought_on": "2025-01-01",
        "cost": "1000",
        "salvage": "2000",
        "method": "straight",
        "life_years": 5,
        "rate": 20,
        "department": store.ward.pk,
    }
    refused = client.post(reverse("inventory:asset_add"), data)
    assert refused.status_code == 400 and b"more at the end" in refused.content
    client.post(reverse("inventory:asset_add"), {**data, "salvage": "100"})
    asset = Asset.objects.get()
    assert asset.number and asset.name == "Autoclave"
    url = reverse("inventory:asset", args=[asset.pk])
    assert client.get(url).status_code == 200


def test_a_count_through_the_screens(client, store):
    gloves = store.item(units=20)
    client.force_login(store.boss)
    client.post(reverse("inventory:counts"), {})
    from apps.inventory.models import StockCount

    count = StockCount.objects.get()
    assert count.lines.get().item == gloves
    assert client.get(reverse("inventory:count", args=[count.pk])).status_code == 200


def test_another_hospital_sees_no_stock(store, tenant_b):
    store.item(units=5)
    with tenant_context(tenant_b):
        assert not Item.objects.exists() and not ItemLevel.objects.exists() and not Asset.objects.exists()


def test_a_new_hospital_starts_with_a_storeroom(tenant_b, branch_b):
    assert stock.ensure_default_storeroom(tenant_b, branch_b)
    assert not stock.ensure_default_storeroom(tenant_b, branch_b)
    assert assets.ensure_default_asset_categories(tenant_b)
    with tenant_context(tenant_b):
        assert Storeroom.objects.count() == 1 and ItemCategory.objects.count() == 6
