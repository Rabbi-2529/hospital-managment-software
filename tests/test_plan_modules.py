"""A plan decides what a hospital sees: its menu, its pages, its figures.

A hospital with no plan sees everything (those were set up by hand). An override on the
hospital beats the plan either way. A medicine shop on the pharmacy plan sees only the pharmacy.
"""

from decimal import Decimal

import pytest

from apps.core.navigation import build_menu
from apps.core.tenancy import tenant_context
from apps.subscriptions.features import APP_MODULES, MODULE_KEYS, app_included
from apps.subscriptions.models import BillingPeriod, Plan

pytestmark = pytest.mark.django_db


@pytest.fixture
def shop_plan(db):
    return Plan.objects.create(
        name="Pharmacy",
        slug="pharmacy",
        price=Decimal("1500.00"),
        period=BillingPeriod.MONTHLY,
        trial_days=14,
        modules=["pharmacy"],
    )


@pytest.fixture
def shop(tenant_a, shop_plan, admin_a):
    tenant_a.plan = shop_plan
    tenant_a.save(update_fields=["plan"])
    admin_a.refresh_from_db()
    return admin_a


def labels(user):
    found = []
    for section in build_menu(user):
        found.append(section["label"])
        found += [child["label"] for child in section.get("children") or []]
    return found


def test_every_module_an_app_belongs_to_is_a_real_one():
    for modules in APP_MODULES.values():
        assert set(modules) <= set(MODULE_KEYS)


def test_a_hospital_without_a_plan_sees_everything(admin_a):
    shown = labels(admin_a)
    assert {"Patients", "Laboratory", "Pharmacy", "Wards & beds"} <= set(shown)


def test_a_shop_sees_the_pharmacy_and_not_the_hospital(shop):
    shown = labels(shop)
    assert "Pharmacy" in shown and "Medicines" in shown and "Suppliers" in shown
    for hidden in (
        "Patients",
        "Laboratory",
        "Appointments",
        "Wards & beds",
        "Billing",
        "Insurers and employers",
    ):
        assert hidden not in shown, hidden
    # What every hospital keeps, shop or not.
    assert "Staff & users" in shown and "Branches" in shown


def test_a_page_outside_the_plan_says_so(client, shop):
    client.force_login(shop)
    response = client.get("/patients/")
    assert response.status_code == 403
    assert "Not in your plan" in response.content.decode()
    assert client.get("/lab/").status_code == 403
    assert client.get("/pharmacy/").status_code == 200


def test_a_page_the_role_leaves_out_still_says_permission(client, tenant_a, user_a):
    client.force_login(user_a)  # no roles at all
    page = client.get("/patients/").content.decode()
    assert "Not in your plan" not in page and "You do not have permission" in page


def test_an_override_adds_a_module_to_the_plan(client, tenant_a, shop):
    tenant_a.feature_overrides = {"lab": True}
    tenant_a.save(update_fields=["feature_overrides"])
    shop.refresh_from_db()
    assert "Laboratory" in labels(shop)
    # The lab sees patients, so the patient register comes with it.
    assert app_included(tenant_a, "patients")


def test_an_override_takes_a_module_away_from_a_hospital_with_no_plan(tenant_a, admin_a):
    tenant_a.feature_overrides = {"pharmacy": False}
    tenant_a.save(update_fields=["feature_overrides"])
    admin_a.refresh_from_db()
    shown = labels(admin_a)
    assert "Counter" not in shown and "Pharmacy today" not in shown
    # Doctors still prescribe from the medicine list.
    assert "Medicines" in shown


def test_the_dashboard_of_a_shop_opens_and_shows_no_hospital_figures(client, shop):
    client.force_login(shop)
    response = client.get("/dashboard/")
    assert response.status_code == 200
    page = response.content.decode()
    assert "/patients/" not in page and "/pharmacy/" in page


def test_a_shop_plan_is_recognised():
    assert Plan(modules=["pharmacy"]).is_shop
    assert Plan(modules=["pharmacy", "inventory"]).is_shop
    assert not Plan(modules=["opd", "pharmacy"]).is_shop
    assert not Plan(modules=[]).is_shop


def test_signing_up_a_shop_asks_for_a_shop(client, shop_plan):
    page = client.get("/signup/?plan=pharmacy").content.decode()
    assert "Shop name" in page and "Create my shop" in page
    assert "Create my hospital" in client.get("/signup/").content.decode()


def test_the_price_list_has_the_shop_plan_and_no_beds_on_it(client, shop_plan):
    page = client.get("/pricing/").content.decode()
    assert "Pharmacy" in page and "?plan=pharmacy" in page
    card = page.split("<h3>Pharmacy</h3>", 1)[1].split("</div>", 1)[0]
    assert "beds" not in card


def test_the_error_pages_say_what_went_wrong(client, admin_a):
    """They filled a block the page they extended did not have, and came out blank."""
    client.force_login(admin_a)
    page = client.get("/no-such-page/").content.decode()
    assert "<h1>Page not found</h1>" in page and 'href="/"' in page


def test_a_shop_is_set_up_without_a_hospitals_furniture(shop_plan):
    from apps.pharmacy.models import Store
    from apps.tenants.services import provision_hospital

    tenant, _admin = provision_hospital(
        name="Green Life Pharmacy", admin_email="owner@greenlife.test", plan=shop_plan
    )
    with tenant_context(tenant):
        assert list(Store.objects.values_list("name", flat=True)) == ["Main pharmacy"]


def test_a_shop_counter_asks_for_a_customer_not_a_patient(client, shop, branch_a):
    from apps.pharmacy.stock import ensure_default_store

    ensure_default_store(shop.tenant, branch_a)
    client.force_login(shop)
    page = client.get("/pharmacy/counter/").content.decode()
    assert "Customer" in page and "inpatient bill" not in page and "/select2/patient/" not in page
    assert "/pharmacy/prescriptions/" not in page
    assert client.get("/pharmacy/prescriptions/").status_code == 403
