from django.apps import apps
from django.core.management import call_command

import pytest

from apps.appointments.models import Appointment
from apps.audit.models import AuditEntry
from apps.billing.models import Bill
from apps.branding.services import get_site_identity
from apps.core.tenancy import tenant_context
from apps.lab.models import LabOrder
from apps.notifications.models import Gateway, Message, MessageState
from apps.patients.models import Patient
from apps.pharmacy.models import Batch
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db

# One model behind each menu the demo fills.
MENUS = [
    "emr.Consultation",
    "radiology.ImagingStudy",
    "emergency.EmergencyVisit",
    "emergency.MedicoLegalCase",
    "ipd.Admission",
    "ipd.DeathRecord",
    "ipd.MedicationDose",
    "theatre.Surgery",
    "bloodbank.Donor",
    "bloodbank.BloodUnit",
    "bloodbank.BloodIssue",
    "ambulance.Trip",
    "pharmacy.Customer",
    "pharmacy.Sale",
    "pharmacy.PurchaseOrder",
    "billing.Refund",
    "billing.Claim",
    "billing.CreditNote",
    "billing.Package",
    "inventory.Item",
    "inventory.Requisition",
    "inventory.Asset",
    "inventory.MaintenanceJob",
    "staff.RosterEntry",
    "hrm.Employee",
    "hrm.Attendance",
    "hrm.LeaveApplication",
    "hrm.PayrollRun",
    "hrm.Loan",
    "accounting.MoneyEntry",
    "accounting.FundMove",
    "notifications.Message",
    "portal.PortalAccount",
]


def test_a_demo_hospital_is_furnished(settings, tmp_path, capsys):
    settings.MEDIA_ROOT = str(tmp_path)
    call_command("seed_demo", tenants=2, staff=12, patients=30, days=3, password="demo-pass-2026")
    hospitals = list(Tenant.objects.filter(slug__in=["lakeview", "greenvalley"]))
    assert len(hospitals) == 2
    for tenant in hospitals:
        with tenant_context(tenant):
            assert Patient.objects.count() == 30
            assert Appointment.objects.exists() and LabOrder.objects.exists()
            assert Bill.objects.exists() and Batch.objects.exists()
            assert get_site_identity(tenant).logo_light
    assert not AuditEntry.objects.filter(
        tenant__in=hospitals, action="create", model="patients.patient"
    ).exists()
    assert "admin@lakeview.demo" in capsys.readouterr().out
    call_command("seed_demo", tenants=1, staff=12, patients=30, days=3)  # a second run leaves it be
    with tenant_context(hospitals[0]):
        assert Patient.objects.count() == 30


def test_an_existing_hospital_can_be_filled(settings, tmp_path, capsys):
    from django.core.management.base import CommandError

    from apps.tenants.services import provision_hospital

    settings.MEDIA_ROOT = str(tmp_path)
    call_command("seed_plans", verbosity=0)
    tenant, admin = provision_hospital(
        name="IGL Hospital",
        slug="igl",
        admin_email="info@igl.test",
        admin_password="Igl-pass-2026!",
        trial_days=30,
    )
    with tenant_context(tenant):  # a live SMS gateway: the demo must still text nobody
        Gateway.objects.create(
            tenant=tenant,
            channel="sms",
            provider="web",
            url="https://sms.example.com/send",
            sender="IGL",
            secret="k-e-y",
            fields="api_key={secret}\nnumber={to}\nmessage={text}",
            good_answer="ok",
        )
    call_command("seed_demo", into="igl", staff=12, patients=25, days=3)
    with tenant_context(tenant):
        assert not Message.objects.filter(state=MessageState.QUEUED).exists()
        assert Patient.objects.count() == 25
        assert Appointment.objects.exists() and LabOrder.objects.exists()
        assert Bill.objects.exists() and Batch.objects.exists()
    admin.refresh_from_db()
    assert admin.check_password("Igl-pass-2026!")  # its own administrator is left alone
    said = capsys.readouterr()
    assert "Password for every demo staff sign-in" in said.out
    assert "not added" not in said.err, said.err  # every menu got its records
    with tenant_context(tenant):
        for model in MENUS:
            assert apps.get_model(model).objects.exists(), model
        before = {model: apps.get_model(model).objects.count() for model in MENUS}
    # A second run adds nothing that is already there, and makes no new staff.
    call_command("seed_demo", into="igl", staff=12, patients=25, days=3)
    said = capsys.readouterr()
    assert "already has records" in said.out and "Password" not in said.out
    with tenant_context(tenant):
        assert {model: apps.get_model(model).objects.count() for model in MENUS} == before
        assert Patient.objects.count() == 25
    with pytest.raises(CommandError, match="No hospital"):
        call_command("seed_demo", into="nowhere")
