"""Bring one MediPOS pharmacy across: its medicines, its stock, its suppliers, its customers
and what each owes.

It reads what MediPOS's own `dumpdata` writes, so nothing here reaches into MediPOS's
database or needs its code. In MediPOS:

    python manage.py dumpdata tenants.tenant outlets.outlet items stock.batch stock.batchstock \
        suppliers.supplier suppliers.supplierledgerentry customers.customer \
        customers.customerledgerentry --output shop.json

Then here: `manage.py import_medipos shop.json --tenant <slug>`.

What is already here is matched and left alone, so running it twice brings nothing in twice:
a medicine by its barcode, its code, or its name, strength and form; a supplier by name; a
customer by phone, or by name when there is no phone; a batch by its medicine, number and
expiry date.

Stock comes in as opening stock, at what each batch cost. What a supplier is owed comes in
as one bill, MEDIPOS-OPENING, due at once. What a customer owes comes in as what they owed
when they started (`Customer.opening_due`).
"""

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify

from apps.core.tenancy import tenant_context
from apps.masters.models import DoseForm, Medicine, MedicineCategory

from .models import Batch, Customer, Store, Supplier, SupplierInvoice, money
from .stock import add_opening_stock

ZERO = Decimal(0)
OPENING_BILL = "MEDIPOS-OPENING"
#: MediPOS lets a batch go without an expiry date. The hospital does not.
NO_EXPIRY_YEARS = 2

#: MediPOS's forms the hospital has no word of its own for.
FORMS = {
    "ointment": DoseForm.CREAM,
    "gel": DoseForm.CREAM,
    "lotion": DoseForm.CREAM,
    "spray": DoseForm.INHALER,
    "granules": DoseForm.SACHET,
    "powder": DoseForm.SACHET,
    "solution": DoseForm.SYRUP,
}


class MediposError(Exception):
    """Something about the file or the choice of shop that stops the import."""


@dataclass
class Summary:
    medicines_new: int = 0
    medicines_matched: int = 0
    batches: int = 0
    units: int = 0
    stock_cost: Decimal = ZERO
    batches_left: int = 0
    expired: int = 0
    no_expiry: int = 0
    suppliers_new: int = 0
    suppliers_matched: int = 0
    supplier_dues: Decimal = ZERO
    customers_new: int = 0
    customers_matched: int = 0
    customer_dues: Decimal = ZERO
    notes: list = field(default_factory=list)

    def lines(self):
        return [
            f"Medicines: {self.medicines_new} new, {self.medicines_matched} already here.",
            f"Stock: {self.batches} batches, {self.units} units, worth {money(self.stock_cost)} at cost.",
            f"Batches already on the shelves, left alone: {self.batches_left}.",
            f"Expired batches not brought across: {self.expired}.",
            f"Batches with no expiry date, given one {NO_EXPIRY_YEARS} years ahead: {self.no_expiry}.",
            f"Suppliers: {self.suppliers_new} new, {self.suppliers_matched} already here; "
            f"owed to them: {money(self.supplier_dues)}.",
            f"Customers: {self.customers_new} new, {self.customers_matched} already here; "
            f"they owe: {money(self.customer_dues)}.",
            *self.notes,
        ]


def read(path):
    """MediPOS's rows, by model: {"items.medicine": {pk: fields}}."""
    try:
        with open(path, encoding="utf-8") as handle:
            rows = json.load(handle)
    except (OSError, ValueError) as exc:
        raise MediposError(f"Could not read {path}: {exc}") from exc
    if not isinstance(rows, list):
        raise MediposError("That is not a file MediPOS's dumpdata wrote.")
    found = defaultdict(dict)
    for row in rows:
        if isinstance(row, dict) and "model" in row and "fields" in row:
            found[row["model"]][row.get("pk")] = row["fields"]
    if not found.get("items.medicine"):
        raise MediposError("There are no medicines in that file.")
    return found


def shops(data):
    """[(pk, name)] of the pharmacies in the file."""
    return [(pk, fields.get("name", "")) for pk, fields in data.get("tenants.tenant", {}).items()]


def _pick(data, shop, outlet):
    tenants = data.get("tenants.tenant", {})
    if shop is None:
        if len(tenants) > 1:
            names = ", ".join(f"{pk} ({fields.get('slug')})" for pk, fields in tenants.items())
            raise MediposError(f"The file has several pharmacies; choose one with --shop: {names}.")
        shop = next(iter(tenants), None)
        if shop is None:
            # A file of one pharmacy's rows only: take the tenant they name.
            shop = next(iter(data["items.medicine"].values())).get("tenant")
    else:
        by_slug = {fields.get("slug"): pk for pk, fields in tenants.items()}
        shop = by_slug.get(shop, shop)
        try:
            shop = int(shop)
        except (TypeError, ValueError) as exc:
            raise MediposError(f"No pharmacy {shop} in the file.") from exc
    outlets = {pk: f for pk, f in data.get("outlets.outlet", {}).items() if f.get("tenant") == shop}
    if outlet is None:
        held = {f["outlet"] for f in data.get("stock.batchstock", {}).values() if f.get("tenant") == shop}
        held &= set(outlets) if outlets else held
        if len(held) > 1:
            names = ", ".join(f"{pk} ({outlets.get(pk, {}).get('name', '')})" for pk in sorted(held))
            raise MediposError(f"Stock is kept in several outlets; choose one with --outlet: {names}.")
        outlet = next(iter(held), None)
    else:
        codes = {f.get("code"): pk for pk, f in outlets.items()}
        outlet = codes.get(outlet, outlet)
        outlet = int(outlet)
    return shop, outlet


def _mine(data, model, shop):
    return {pk: f for pk, f in data.get(model, {}).items() if f.get("tenant") == shop}


def _balances(entries, owner):
    """{owner pk: debit - credit} over a MediPOS ledger. Its opening balance is a line in it."""
    found = defaultdict(Decimal)
    for fields in entries.values():
        found[fields[owner]] += Decimal(str(fields.get("debit") or 0)) - Decimal(
            str(fields.get("credit") or 0)
        )
    return found


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


@transaction.atomic
def bring_across(data, tenant, *, store=None, shop=None, outlet=None, dry_run=False):
    """Bring one MediPOS pharmacy's lot into `tenant`. Returns a Summary.

    With `dry_run` it all happens and is then undone, to see what it would do.
    """
    shop, outlet = _pick(data, shop, outlet)
    summary = Summary()
    with tenant_context(tenant):
        if store is None:
            store = Store.objects.filter(sells=True).order_by("pk").first()
        if store is None:
            raise MediposError("This business has no store that sells. Add one first.")
        medicines = _medicines(data, shop, tenant, summary)
        _suppliers(data, shop, tenant, summary)
        _stock(data, shop, outlet, store, medicines, summary)
        _customers(data, shop, tenant, summary)
        if dry_run:
            transaction.set_rollback(True)
            summary.notes.append("Nothing was kept: that was a dry run.")
    return summary


def _medicines(data, shop, tenant, summary):
    names = {
        model: data.get(model, {}) for model in ("items.generic", "items.manufacturer", "items.category")
    }
    categories = {}
    found = {}
    for pk, f in _mine(data, "items.medicine", shop).items():
        form = f.get("dosage_form") or ""
        if f.get("kind") == "general":
            form = DoseForm.DEVICE
        form = FORMS.get(form, form)
        if form not in DoseForm.values:
            form = DoseForm.OTHER
        brand = (f.get("name") or "").strip()[:120]
        strength = (f.get("strength") or "").strip()[:60]
        barcode, code = (f.get("barcode") or "").strip(), (f.get("code") or "").strip()[:30]
        medicine = (
            (barcode and Medicine.objects.filter(barcode=barcode).first())
            or (code and Medicine.objects.filter(code=code).first())
            or Medicine.objects.filter(brand_name=brand, strength=strength, dose_form=form).first()
        )
        if medicine is not None:
            summary.medicines_matched += 1
            found[pk] = medicine
            continue
        generic = names["items.generic"].get(f.get("generic"), {}).get("name") or brand
        maker = names["items.manufacturer"].get(f.get("manufacturer"), {}).get("name") or ""
        category = None
        kind = names["items.category"].get(f.get("category"), {}).get("name")
        if kind:
            category = categories.get(kind) or _category(tenant, kind)
            categories[kind] = category
        medicine = Medicine.objects.create(
            tenant=tenant,
            brand_name=brand,
            generic_name=generic[:160],
            strength=strength,
            dose_form=form,
            category=category,
            manufacturer=maker[:120],
            code=code,
            barcode=barcode,
            units_per_pack=max(int(f.get("conversion") or 1), 1),
            strip_size=f.get("strip_size") or None,
            mrp=money(Decimal(str(f.get("sale_price") or 0))),
            is_active=bool(f.get("is_active", True)),
        )
        summary.medicines_new += 1
        found[pk] = medicine
    return found


def _category(tenant, name):
    found = MedicineCategory.objects.filter(name__iexact=name).first()
    if found is not None:
        return found
    base = (slugify(name).replace("-", "").upper() or "CAT")[:12]
    code, n = base, 1
    while MedicineCategory.objects.filter(code=code).exists():
        n += 1
        code = f"{base[:12]}{n}"
    return MedicineCategory.objects.create(tenant=tenant, name=name[:100], code=code)


def _suppliers(data, shop, tenant, summary):
    owed = _balances(_mine(data, "suppliers.supplierledgerentry", shop), "supplier")
    found = {}
    today = timezone.localdate()
    for pk, f in _mine(data, "suppliers.supplier", shop).items():
        name = (f.get("name") or "").strip()[:120]
        supplier = Supplier.objects.filter(name=name).first()
        if supplier is None:
            supplier = Supplier.objects.create(
                tenant=tenant,
                name=name,
                contact_name=(f.get("contact_person") or "")[:100],
                phone=(f.get("phone") or "")[:30],
                email=f.get("email") or "",
                address=(f.get("address") or "")[:250],
                is_active=bool(f.get("is_active", True)),
            )
            summary.suppliers_new += 1
        else:
            summary.suppliers_matched += 1
        found[pk] = supplier
        # MediPOS's supplier ledger: a credit is what the shop came to owe them.
        due = money(-owed.get(pk, ZERO))
        if (
            due > 0
            and not SupplierInvoice.objects.filter(supplier=supplier, invoice_no=OPENING_BILL).exists()
        ):
            SupplierInvoice.objects.create(
                tenant=tenant,
                supplier=supplier,
                invoice_no=OPENING_BILL,
                invoice_date=today,
                due_on=today,
                amount=due,
                note="Owed when the shop came across from MediPOS.",
            )
            summary.supplier_dues += due
        elif due < 0:
            summary.notes.append(f"{name} owed the shop {-due}; that was not brought across.")
    return found


def _stock(data, shop, outlet, store, medicines, summary):
    batches = data.get("stock.batch", {})
    prices = data.get("items.medicine", {})
    today = timezone.localdate()
    for f in _mine(data, "stock.batchstock", shop).values():
        units = int(f.get("quantity") or 0)
        if f.get("outlet") != outlet or units <= 0:
            continue
        batch = batches.get(f.get("batch"), {})
        medicine = medicines.get(f.get("medicine") or batch.get("medicine"))
        if medicine is None:
            continue
        expires = _day(batch.get("expiry_date"))
        if expires is None:
            expires = today + timedelta(days=365 * NO_EXPIRY_YEARS)
            summary.no_expiry += 1
        if expires < today:
            summary.expired += 1
            continue
        number = (batch.get("batch_no") or "").strip()[:40] or "MEDIPOS"
        if Batch.objects.filter(medicine=medicine, batch_no=number, expires_on=expires).exists():
            summary.batches_left += 1
            continue
        cost = Decimal(str(batch.get("unit_cost") or 0))
        price = Decimal(
            str(prices.get(f.get("medicine") or batch.get("medicine"), {}).get("sale_price") or 0)
        )
        add_opening_stock(
            store,
            medicine=medicine,
            batch_no=number,
            expires_on=expires,
            units=units,
            sale_price=money(price),
            unit_cost=cost,
        )
        summary.batches += 1
        summary.units += units
        summary.stock_cost += units * cost


def _customers(data, shop, tenant, summary):
    owes = _balances(_mine(data, "customers.customerledgerentry", shop), "customer")
    for pk, f in _mine(data, "customers.customer", shop).items():
        name = (f.get("name") or "").strip()[:120]
        phone = (f.get("phone") or "").strip()[:30]
        found = Customer.objects.filter(phone=phone).first() if phone else None
        found = found or (None if phone else Customer.objects.filter(name=name, phone="").first())
        if found is not None:
            summary.customers_matched += 1
            continue
        due = money(owes.get(pk, ZERO))
        limit = f.get("credit_limit")
        # MediPOS: no limit at all. Here a limit is a number; what they owe already will do.
        limit = money(Decimal(str(limit))) if limit not in (None, "") else max(due, ZERO)
        Customer.objects.create(
            tenant=tenant,
            name=name,
            phone=phone,
            address=(f.get("address") or "")[:250],
            credit_limit=limit,
            discount_percent=Decimal(str(f.get("default_discount") or 0)),
            points=max(int(f.get("points") or 0), 0),
            opening_due=due,
            note=(f.get("notes") or "")[:250],
            is_active=bool(f.get("is_active", True)),
        )
        summary.customers_new += 1
        summary.customer_dues += due
