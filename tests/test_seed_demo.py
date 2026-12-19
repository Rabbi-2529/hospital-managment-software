from django.core.management import call_command

import pytest

from apps.appointments.models import Appointment
from apps.audit.models import AuditEntry
from apps.billing.models import Bill
from apps.branding.services import get_site_identity
from apps.core.tenancy import tenant_context
from apps.lab.models import LabOrder
from apps.patients.models import Patient
from apps.pharmacy.models import Batch
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db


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
