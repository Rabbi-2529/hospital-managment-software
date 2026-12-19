"""MediPOS M6: one MediPOS pharmacy brought across, from what its dumpdata writes."""

import json
from datetime import timedelta
from decimal import Decimal

from django.core.management import CommandError, call_command
from django.utils import timezone

import pytest

from apps.core.tenancy import tenant_context
from apps.masters.models import DoseForm, Medicine
from apps.pharmacy.medipos import OPENING_BILL
from apps.pharmacy.models import Batch, Customer, StockLevel, Supplier, SupplierInvoice

from .test_ipd import doctor, make_patient, patient, wards  # noqa: F401
from .test_pharmacy import shop  # noqa: F401

pytestmark = pytest.mark.django_db
D = Decimal


def row(model, pk, **fields):
    return {"model": model, "pk": pk, "fields": {"tenant": 1, **fields}}


def day(days):
    return (timezone.localdate() + timedelta(days=days)).isoformat()


@pytest.fixture
def dump(tmp_path):
    """One pharmacy, two outlets; a medicine in a cream MediPOS calls a gel, one expired batch."""
    rows = [
        {"model": "tenants.tenant", "pk": 1, "fields": {"name": "Lazz", "slug": "lazz"}},
        row("outlets.outlet", 1, name="Main", code="MAIN"),
        row("outlets.outlet", 2, name="Gulshan", code="GUL"),
        row("items.generic", 1, name="Diclofenac"),
        row("items.manufacturer", 1, name="Beximco"),
        row("items.category", 1, name="Pain relief"),
        row(
            "items.medicine",
            1,
            name="Voltalin",
            strength="1%",
            dosage_form="gel",
            generic=1,
            manufacturer=1,
            category=1,
            code="V1",
            barcode="8940001",
            conversion=1,
            strip_size=None,
            sale_price="120.00",
            kind="medicine",
            is_active=True,
        ),
        row(
            "items.medicine",
            2,
            name="Bandage",
            strength="",
            dosage_form="",
            kind="general",
            code="",
            barcode="",
            conversion=12,
            strip_size=None,
            sale_price="15.00",
            is_active=True,
        ),
        row("stock.batch", 1, medicine=1, batch_no="G1", expiry_date=day(300), unit_cost="80.0000"),
        row("stock.batch", 2, medicine=1, batch_no="OLD", expiry_date=day(-3), unit_cost="80.0000"),
        row("stock.batch", 3, medicine=2, batch_no="", expiry_date=None, unit_cost="9.0000"),
        row("stock.batchstock", 1, outlet=1, batch=1, medicine=1, quantity=10),
        row("stock.batchstock", 2, outlet=1, batch=2, medicine=1, quantity=4),
        row("stock.batchstock", 3, outlet=1, batch=3, medicine=2, quantity=24),
        row("stock.batchstock", 4, outlet=2, batch=1, medicine=1, quantity=7),
        row("suppliers.supplier", 1, name="Beximco Depot", phone="0170", is_active=True),
        row("suppliers.supplierledgerentry", 1, supplier=1, kind="opening", debit="0", credit="500.00"),
        row("suppliers.supplierledgerentry", 2, supplier=1, kind="payment", debit="200.00", credit="0"),
        row(
            "customers.customer",
            1,
            name="Karim",
            phone="01800",
            credit_limit=None,
            default_discount="5.00",
            points=12,
            is_active=True,
        ),
        row("customers.customerledgerentry", 1, customer=1, kind="sale", debit="60.50", credit="0"),
        row(
            "customers.customer",
            2,
            name="Rina",
            phone="",
            credit_limit="300.00",
            default_discount="0",
            points=0,
            is_active=True,
        ),
    ]
    path = tmp_path / "shop.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    return str(path)


def bring(dump_, shop_, *extra):
    call_command("import_medipos", dump_, "--tenant", shop_.tenant.slug, *extra)


def test_a_shop_comes_across_once(dump, shop, capsys):  # noqa: F811
    with pytest.raises(CommandError, match="several outlets"):
        bring(dump, shop)
    bring(dump, shop, "--outlet", "MAIN")
    said = capsys.readouterr().out
    assert "2 new" in said and "Expired batches not brought across: 1" in said
    with tenant_context(shop.tenant):
        gel = Medicine.objects.get(barcode="8940001")
        assert (gel.dose_form, gel.generic_name, gel.manufacturer) == (
            DoseForm.CREAM,
            "Diclofenac",
            "Beximco",
        )
        assert gel.category.name == "Pain relief" and gel.mrp == D("120.00")
        bandage = Medicine.objects.get(brand_name="Bandage")
        assert bandage.dose_form == DoseForm.DEVICE and bandage.units_per_pack == 12
        assert (
            StockLevel.objects.filter(store=shop.main, batch__medicine=gel).units() == 10
        )  # the main outlet's
        loose = Batch.objects.get(medicine=bandage)
        assert loose.batch_no == "MEDIPOS" and loose.expires_on > timezone.localdate() + timedelta(days=700)
        assert loose.unit_cost == D("9.0000") and loose.sale_price == D("15.00")

        depot = Supplier.objects.get(name="Beximco Depot")
        assert SupplierInvoice.objects.get(supplier=depot, invoice_no=OPENING_BILL).amount == D("300.00")
        karim = Customer.objects.get(phone="01800")
        assert (karim.balance, karim.credit_limit, karim.discount_percent, karim.points) == (
            D("60.50"),
            D("60.50"),
            D("5.00"),
            12,
        )
        assert Customer.objects.get(name="Rina").credit_limit == D("300.00")

    bring(dump, shop, "--outlet", "1")
    again = capsys.readouterr().out
    assert "0 new, 2 already here" in again and "left alone: 2" in again
    with tenant_context(shop.tenant):
        assert StockLevel.objects.filter(store=shop.main, batch__medicine=gel).units() == 10
        assert SupplierInvoice.objects.filter(invoice_no=OPENING_BILL).count() == 1
        assert Customer.objects.filter(phone="01800").count() == 1


def test_a_dry_run_keeps_nothing(dump, shop, capsys):  # noqa: F811
    bring(dump, shop, "--outlet", "GUL", "--dry-run")
    assert "Nothing was kept" in capsys.readouterr().out
    with tenant_context(shop.tenant):
        assert not Medicine.objects.filter(barcode="8940001").exists()


def test_what_is_wrong_is_said(tmp_path, dump, shop):  # noqa: F811
    with pytest.raises(CommandError, match="No business"):
        call_command("import_medipos", dump, "--tenant", "nobody")
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    with pytest.raises(CommandError, match="dumpdata"):
        bring(str(bad), shop)
    with pytest.raises(CommandError, match="Could not read"):
        bring(str(tmp_path / "missing.json"), shop)
    with pytest.raises(CommandError, match="No pharmacy"):
        bring(dump, shop, "--shop", "elsewhere", "--outlet", "1")
