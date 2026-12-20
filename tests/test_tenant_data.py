"""Handing a hospital its data, removing a hospital for good, and backups that restore."""

import json
import zipfile
from datetime import datetime, timedelta

from django.core.management import call_command
from django.db import connection

import pytest

from apps.core import backups, tenant_data
from apps.core.tenancy import tenant_context
from apps.patients.models import Patient
from apps.tenants.models import Tenant

from .test_ipd import make_patient

pytestmark = pytest.mark.django_db


@pytest.fixture
def two_hospitals(admin_a, admin_b, branch_a, branch_b, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    ours = make_patient(branch_a.tenant, branch_a, name="Ours Patient")
    theirs = make_patient(branch_b.tenant, branch_b, name="Their Patient")
    folder = tmp_path / "media" / branch_a.tenant.media_prefix / "patient-docs"
    folder.mkdir(parents=True)
    (folder / "x.pdf").write_bytes(b"%PDF-1.4")
    return ours, theirs


def test_the_export_has_the_hospitals_rows_and_files_and_no_secrets(two_hospitals, tenant_a, tmp_path):
    target = tmp_path / "a.zip"
    manifest = tenant_data.export(tenant_a, target)
    assert manifest["rows"]["patients.Patient"] == 1 and manifest["files"] == 1
    with zipfile.ZipFile(target) as box:
        names = box.namelist()
        assert "files/patient-docs/x.pdf" in names and "manifest.json" in names
        patients = json.loads(box.read("data/patients.patient.json"))
        users = json.loads(box.read("data/accounts.user.json"))
    assert [p["fields"]["full_name"] for p in patients] == ["Ours Patient"]
    assert all(u["fields"]["password"] is None for u in users)
    assert "data/accounts.user_roles.json" in names


def test_the_command_writes_the_zip(two_hospitals, tenant_a, tmp_path, capsys):
    call_command("tenant_export", tenant=tenant_a.slug, output=str(tmp_path / "out.zip"))
    assert (tmp_path / "out.zip").exists()


def test_without_confirming_nothing_is_purged(two_hospitals, tenant_a):
    call_command("tenant_purge", tenant=tenant_a.slug)
    assert Tenant.objects.filter(pk=tenant_a.pk).exists()


def test_a_purge_removes_one_hospital_and_nothing_else(
    two_hospitals, tenant_a, tenant_b, tmp_path, django_capture_on_commit_callbacks
):
    _ours, theirs = two_hospitals
    folder = tenant_data.media_folder(tenant_a)
    with tenant_context(tenant_a):
        patient = Patient.objects.get()
        patient.phone = "01711000222"
        patient.save()  # leaves an audit entry, which goes too
    with django_capture_on_commit_callbacks(execute=True):
        call_command(
            "tenant_purge", tenant=tenant_a.slug, confirm=tenant_a.slug, export_to=str(tmp_path / "last.zip")
        )
    assert not Tenant.objects.filter(pk=tenant_a.pk).exists()
    assert tenant_data.counts(Tenant(pk=tenant_a.pk)) == {}
    assert (tmp_path / "last.zip").exists()
    with tenant_context(tenant_b):
        assert Patient.objects.get().pk == theirs.pk
    assert not folder.exists()


@pytest.mark.django_db(transaction=True)
def test_a_backup_restores(settings, tmp_path, tenant_a):
    settings.BACKUP_DIR = str(tmp_path / "backups")
    made = backups.make()
    found = backups.drill(made[0])
    if connection.vendor == "postgresql":  # without a drill database it only reads the copy back
        assert found["copy"] == made[0].name
    else:
        assert found["tables"] > 100 and found["rows"] > 0


def test_the_rota_keeps_days_weeks_and_months(settings, tmp_path):
    settings.BACKUP_DIR = str(tmp_path)
    start = datetime(2026, 12, 19, 2, 0)
    for n in range(120):
        when = start - timedelta(days=n)
        (tmp_path / f"db-{when:%Y%m%d-%H%M%S}.sqlite3.gz").write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("not ours")
    backups.rotate(daily=7, weekly=4, monthly=6)
    left = sorted(p.name for p in tmp_path.glob("db-*"))
    assert len(left) <= 7 + 4 + 6 and "db-20261219-020000.sqlite3.gz" in left
    assert any(name.startswith("db-202609") for name in left)  # a month back is still there
    assert (tmp_path / "notes.txt").exists()
