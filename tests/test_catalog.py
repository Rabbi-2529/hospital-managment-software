"""DGDA's register: read as DGDA exports it, searched, and adopted into a hospital's own list."""

from decimal import Decimal
from io import StringIO

from django.core.management import call_command

import pytest

from apps.catalog import services
from apps.catalog.models import CatalogMedicine
from apps.core.tenancy import tenant_context
from apps.masters.models import DoseForm, Medicine

pytestmark = pytest.mark.django_db

DGDA_EXPORT = [
    ["SL", "Company", "Trade Name", "Generic Name With Strength", "Dosage Form", "DAR No"],
    ["1", "Beximco Pharmaceuticals Ltd.", "Napa", "Paracetamol 500 mg", "Tablet", "032-0001-001"],
    ["2", "Beximco Pharmaceuticals Ltd.", "Napa", "Paracetamol 120 mg/5 ml", "Suspension", "032-0002-001"],
    ["3", "Square Pharmaceuticals PLC", "Seclo", "Omeprazole 20 mg", "Capsule", "006-0001-002"],
    ["4", "Square Pharmaceuticals PLC", "Ventolin", "Salbutamol 100 mcg/puff", "Inhalation Aerosol", ""],
    ["5", "AB Life Science", "Acetone BP (API)", "Acetone 1000 ml", "Liter", ""],
    ["6", "Beximco Pharmaceuticals Ltd.", "Napa", "Paracetamol 500 mg", "Tablet", "032-0001-001"],
    ["7", "Somebody", "", "Nothing 1 mg", "Tablet", ""],
]


@pytest.fixture
def register(db):
    services.import_catalog(DGDA_EXPORT)
    return CatalogMedicine.objects.all()


def test_dgda_export_is_read_as_it_comes():
    result = services.import_catalog(DGDA_EXPORT)
    assert (result.created, result.duplicates, result.not_for_pharmacies) == (4, 1, 1)
    assert [number for number, _problem in result.errors] == [8]
    napa = CatalogMedicine.objects.get(brand_name="Napa", strength="500 mg")
    assert napa.generic_name == "Paracetamol" and napa.dose_form == DoseForm.TABLET
    assert napa.manufacturer == "Beximco Pharmaceuticals Ltd." and napa.dar_number == "032-0001-001"
    assert CatalogMedicine.objects.get(brand_name="Ventolin").dose_form == DoseForm.INHALER


def test_loading_again_refreshes_and_adds_nothing(register):
    again = services.import_catalog(DGDA_EXPORT)
    assert (again.created, again.updated) == (0, 4)
    assert CatalogMedicine.objects.count() == 4


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Meropenem 1 gm/vial", ("Meropenem", "1 gm/vial")),
        ("Isoniazid + Rifampicin 75 mg + 150 mg", ("Isoniazid + Rifampicin", "75 mg + 150 mg")),
        ("Polyethylene Glycol 3350 17 gm", ("Polyethylene Glycol 3350", "17 gm")),
        ("Vitamin B Complex", ("Vitamin B Complex", "")),
        ("Thiamine .5 mg", ("Thiamine", "0.5 mg")),
    ],
)
def test_generic_and_strength_are_split(text, expected):
    assert services.split_generic_strength(text) == expected


@pytest.mark.parametrize(
    "registered, form",
    [
        ("Inhalation Capsule", DoseForm.INHALER),
        ("Eye Drops", DoseForm.DROPS),
        ("Powder For Suspension", DoseForm.SUSPENSION),
        ("IV/IM Injection", DoseForm.INJECTION),
        ("Xr Tablet", DoseForm.TABLET),
        ("Oral Saline", DoseForm.SACHET),
        ("Shampoo", DoseForm.OTHER),
    ],
)
def test_dgdas_forms_become_ours(registered, form):
    assert services.dose_form(registered) == form


def test_every_word_is_searched(register):
    found = services.search(CatalogMedicine.objects.all(), "napa 120")
    assert [row.strength for row in found] == ["120 mg/5 ml"]
    assert services.search(CatalogMedicine.objects.all(), "square omeprazole").count() == 1


def test_adopting_copies_into_the_hospitals_own_list_once(register, tenant_a, tenant_b):
    napa = CatalogMedicine.objects.get(brand_name="Napa", strength="500 mg")
    with tenant_context(tenant_a):
        assert services.adopt([napa]) == (1, 0)
        assert services.adopt([napa]) == (0, 1)
        own = Medicine.objects.get()
        assert (own.brand_name, own.generic_name, own.strength, own.catalog_ref) == (
            "Napa",
            "Paracetamol",
            "500 mg",
            napa,
        )
    with tenant_context(tenant_b):
        assert not Medicine.objects.exists()


def test_a_medicine_typed_in_by_hand_is_linked_not_doubled(register, tenant_a):
    napa = CatalogMedicine.objects.get(brand_name="Napa", strength="500 mg")
    with tenant_context(tenant_a):
        mine = Medicine.objects.create(brand_name="Napa", generic_name="Paracetamol", strength="500 mg")
        assert services.adopt([napa]) == (0, 1)
        mine.refresh_from_db()
        assert mine.catalog_ref == napa and Medicine.objects.count() == 1


def test_the_command_loads_the_register_that_ships(tmp_path):
    out = StringIO()
    path = tmp_path / "list.csv"
    path.write_text("\n".join(",".join(row) for row in DGDA_EXPORT), encoding="utf-8")
    call_command("import_catalog", str(path), stdout=out)
    assert "4 added" in out.getvalue()


def test_the_catalogue_page_searches_and_adds(client, admin_a, register):
    client.force_login(admin_a)
    assert client.get("/pharmacy/catalogue/").status_code == 200
    data = client.get("/pharmacy/catalogue/data/", {"search[value]": "napa 500", "draw": 1}).json()
    assert data["recordsFiltered"] == 1 and data["data"][0]["ours"] is False
    napa = data["data"][0]["pick"]

    response = client.post("/pharmacy/catalogue/add/", {"pick": [napa]})
    assert response.status_code == 302
    with tenant_context(admin_a.tenant):
        assert Medicine.objects.filter(catalog_ref_id=napa).exists()
    data = client.get("/pharmacy/catalogue/data/", {"search[value]": "napa 500", "draw": 2}).json()
    assert data["data"][0]["ours"] is True
    missing = client.get("/pharmacy/catalogue/data/", {"missing": "1", "draw": 3}).json()
    assert napa not in [row["pick"] for row in missing["data"]]


def test_a_shop_may_use_the_catalogue(client, admin_a, register):
    from apps.subscriptions.models import Plan

    tenant = admin_a.tenant
    tenant.plan = Plan.objects.create(name="Shop", slug="shop", price=Decimal("1"), modules=["pharmacy"])
    tenant.save(update_fields=["plan"])
    admin_a.refresh_from_db()
    client.force_login(admin_a)
    assert client.get("/pharmacy/catalogue/").status_code == 200


def test_labels_carry_a_code_the_counter_can_scan(client, admin_a, tenant_a):
    with tenant_context(tenant_a):
        plain = Medicine.objects.create(brand_name="Seclo", generic_name="Omeprazole", mrp=Decimal("7.00"))
        packed = Medicine.objects.create(
            brand_name="Napa", generic_name="Paracetamol", barcode="8941100500017"
        )
        assert Medicine.objects.scanned(plain.scan_code) == plain
        assert Medicine.objects.scanned("8941100500017") == packed
        assert Medicine.objects.scanned("MED999999") is None
    client.force_login(admin_a)
    assert client.get("/pharmacy/labels/").status_code == 200
    page = client.get(
        "/pharmacy/labels/print/", {"medicine": [plain.pk, packed.pk], "copies": [3, 1]}
    ).content.decode()
    assert page.count('class="tube-label"') == 4
    assert plain.scan_code in page and "8941100500017" in page and "7.00" in page and "<svg" in page
