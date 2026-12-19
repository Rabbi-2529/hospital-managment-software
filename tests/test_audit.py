"""The audit trail: every change, who made it and from where; record opens; putting back."""

from django.urls import reverse

import pytest

from apps.audit.models import AuditEntry
from apps.core.tenancy import tenant_context
from apps.patients.models import PatientAllergy as Allergy

from .test_ipd import make_patient, patient  # noqa: F401

pytestmark = pytest.mark.django_db


def test_a_change_is_written_with_before_and_after(client, admin_a, patient):  # noqa: F811
    client.force_login(admin_a)
    with tenant_context(patient.tenant):
        patient.phone = "01711000999"
        patient.save()
        entry = AuditEntry.objects.filter(model="patients.patient", action="update").latest("at")
        assert entry.changes["phone"][1] == "01711000999"
        assert entry.tenant_id == patient.tenant_id and entry.who == "system"


def test_who_opened_a_record_is_written_once_a_while(client, admin_a, patient):  # noqa: F811
    client.force_login(admin_a)
    url = reverse("patients:detail", args=[patient.pk])
    client.get(url, REMOTE_ADDR="10.0.0.7")
    client.get(url, REMOTE_ADDR="10.0.0.7")
    seen = AuditEntry.objects.filter(action="view", object_id=str(patient.pk))
    assert seen.count() == 1
    assert seen.get().user == admin_a and seen.get().ip_address == "10.0.0.7"


def test_a_request_names_who_made_the_change(client, admin_a, patient):  # noqa: F811
    client.force_login(admin_a)
    url = reverse("audit:list")
    assert client.get(url).status_code == 200
    with tenant_context(patient.tenant):
        AuditEntry.objects.all().delete()
    response = client.post(
        reverse("patients:sub_add", args=[patient.pk, "allergy"]),
        {
            "substance": "Penicillin",
            "kind": "drug",
            "severity": "severe",
            "reaction": "Rash",
            "noted_on": "2026-12-01",
        },
        REMOTE_ADDR="10.0.0.9",
    )
    assert response.status_code == 302
    entry = AuditEntry.objects.get(model="patients.patientallergy", action="create")
    assert entry.user == admin_a and entry.ip_address == "10.0.0.9" and "Admin" in entry.who


def test_a_deleted_row_can_be_put_back(client, admin_a, patient):  # noqa: F811
    with tenant_context(patient.tenant):
        allergy = Allergy.objects.create(tenant=patient.tenant, patient=patient, substance="Sulfa")
        pk = allergy.pk
        allergy.delete()
        gone = AuditEntry.objects.get(action="delete", model="patients.patientallergy", object_id=str(pk))
    client.force_login(admin_a)
    page = client.get(reverse("audit:entry", args=[gone.pk]))
    assert page.status_code == 200 and b"Put it back" in page.content
    client.post(reverse("audit:entry", args=[gone.pk]))
    with tenant_context(patient.tenant):
        assert Allergy.objects.get(pk=pk).substance == "Sulfa"
        assert AuditEntry.objects.filter(action="restore", object_id=str(pk)).exists()


def test_another_hospitals_trail_is_not_shown(client, admin_b, patient):  # noqa: F811
    with tenant_context(patient.tenant):
        patient.phone = "01711000111"
        patient.save()
        mine = AuditEntry.objects.filter(tenant=patient.tenant).first()
    client.force_login(admin_b)
    assert client.get(reverse("audit:entry", args=[mine.pk])).status_code == 404
    data = client.get(reverse("audit:table")).json()
    assert all(str(patient) not in str(row) for row in data["data"])


def test_passwords_are_never_written(user_a):
    user_a.set_password("a-new-pass-9876")
    user_a.save()
    entry = AuditEntry.objects.filter(model="accounts.user", object_id=str(user_a.pk)).latest("at")
    assert "a-new-pass" not in str(entry.changes) and "pbkdf2" not in str(entry.changes)


def test_deleting_a_hospital_takes_its_trail_and_leaves_one_line(tenant_b):
    from django.db import connection

    from apps.tenants.models import TenantDomain

    TenantDomain.objects.create(tenant=tenant_b, hostname="care.beta.test")
    pk = tenant_b.pk
    assert AuditEntry.objects.filter(tenant_id=pk).exists()
    tenant_b.delete()
    connection.check_constraints()
    assert not AuditEntry.objects.filter(tenant_id=pk).exists()
    assert (
        AuditEntry.objects.get(model="tenants.tenant", object_id=str(pk), action="delete").tenant_id is None
    )
