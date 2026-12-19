"""Inventory, HR and payroll, and the books, each sold on its own.

A business on one of them sees that part and nothing of the hospital's: not in its menu, not
in its report centre, not on its pages. A full plan, or a hospital with no plan, sees it all.
"""

from decimal import Decimal

import pytest

from apps.reports.kit import reports_for
from apps.subscriptions.models import BillingPeriod, Plan

from .test_plan_modules import labels

pytestmark = pytest.mark.django_db


def put_on(tenant, admin, *modules):
    plan = Plan.objects.create(
        name="/".join(modules),
        slug="-".join(modules),
        price=Decimal("2000"),
        period=BillingPeriod.MONTHLY,
        modules=list(modules),
    )
    tenant.plan = plan
    tenant.save(update_fields=["plan"])
    admin.refresh_from_db()
    return plan


def reports(user):
    return {report.key for _group, rows in reports_for(user) for report in rows}


HOSPITAL = ("Patients", "Laboratory", "Appointments", "Wards & beds", "Billing", "Pharmacy")


def test_a_store_on_its_own(client, tenant_a, admin_a):
    put_on(tenant_a, admin_a, "inventory")
    shown = labels(admin_a)
    assert not set(HOSPITAL) & set(shown)
    assert any("Requisitions" == label or "Assets" == label for label in shown)
    assert reports(admin_a) == set()  # the store's figures are on its own pages
    client.force_login(admin_a)
    assert client.get("/patients/").status_code == 403
    assert client.get("/reports/visits/").status_code in (403, 404)


def test_hr_and_payroll_on_their_own(client, tenant_a, admin_a):
    put_on(tenant_a, admin_a, "hr")
    shown = labels(admin_a)
    assert not set(HOSPITAL) & set(shown)
    assert "Payroll" in shown or "Pay runs" in shown or "Attendance" in shown
    assert not reports(admin_a) & {"visits", "census", "revenue", "medicine_sales", "shop_days"}
    client.force_login(admin_a)
    assert client.get("/hr/").status_code == 200
    assert client.get("/pharmacy/").status_code == 403


def test_a_shop_no_longer_sees_the_clinics_reports(tenant_a, admin_a):
    put_on(tenant_a, admin_a, "pharmacy")
    shown = reports(admin_a)
    assert {"medicine_sales", "shop_days", "shop_customers"} <= shown
    assert not shown & {"visits", "doctors", "patients", "diagnoses", "census", "stays", "lab_times"}


def test_each_clinic_brings_its_own_reports(tenant_a, admin_a):
    put_on(tenant_a, admin_a, "opd", "billing")
    shown = reports(admin_a)
    assert {"visits", "doctors", "patients", "diagnoses", "revenue"} <= shown
    assert not shown & {"census", "stays", "emergency", "lab_times", "imaging_times", "medicine_sales"}


def test_a_full_hospital_sees_every_report(tenant_a, admin_a):
    from apps.reports.kit import REPORTS

    assert reports(admin_a) == set(REPORTS)  # no plan: everything


def test_signing_up_a_business_asks_for_a_business(client):
    Plan.objects.create(name="HR and payroll", slug="hr-payroll", modules=["hr"])
    page = client.get("/signup/?plan=hr-payroll").content.decode()
    assert "Business name" in page and "Create my business" in page and "Create my shop" not in page


def test_the_plans_are_on_the_price_list():
    from django.core.management import call_command

    call_command("seed_plans", verbosity=0)
    found = {plan.slug: plan for plan in Plan.objects.all()}
    assert found["inventory"].modules == ["inventory"] and not found["inventory"].sees_patients
    assert found["hr-payroll"].modules == ["hr"] and found["accounts"].modules == ["accounting"]
    assert "accounting" in found["hospital"].modules and "accounting" in found["group"].modules
    assert found["hospital"].sees_patients and found["pharmacy"].is_shop
