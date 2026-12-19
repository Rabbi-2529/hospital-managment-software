"""Sensitive values are encrypted in the database and everything that reads or finds them still works."""

from django.core.management import call_command
from django.db import connection
from django.urls import reverse

import pytest

from apps.audit import capture
from apps.audit.models import AuditEntry
from apps.core import crypto
from apps.core.tenancy import tenant_context
from apps.patients import services
from apps.patients.models import Patient

from .test_ipd import make_patient

pytestmark = pytest.mark.django_db

NID = "1990123456789"


def _raw(table, column, pk):
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {column} FROM {table} WHERE id = %s", [pk])
        return cursor.fetchone()[0]


@pytest.fixture
def known(tenant_a, branch_a):
    patient = make_patient(tenant_a, branch_a, name="Nasrin Akter")
    with tenant_context(tenant_a):
        patient.nid = NID
        patient.passport_no = "BX0123456"
        patient.save()
    return patient


def test_the_database_holds_a_token_and_the_model_the_number(known):
    stored = _raw("patients_patient", "nid", known.pk)
    assert stored.startswith("fernet:") and NID not in stored
    assert "BX0123456" not in _raw("patients_patient", "passport_no", known.pk)
    assert Patient._base_manager.get(pk=known.pk).nid == NID
    assert Patient._base_manager.filter(pk=known.pk).values_list("nid", flat=True)[0] == NID


def test_the_same_number_encrypts_differently_but_is_found_by_its_fingerprint(known, tenant_a):
    assert crypto.encrypt(NID) != crypto.encrypt(NID)
    with tenant_context(tenant_a):
        assert list(Patient.objects.search(f"  {NID} ")) == [known]
        assert not Patient.objects.search(NID[:6]).filter(pk=known.pk).exists()
        found = services.find_duplicates(tenant=tenant_a, full_name="Somebody Else", nid=NID)
    assert known in [match.patient for match in found]


def test_the_patient_picker_finds_the_whole_number(client, admin_a, known):
    client.force_login(admin_a)
    data = client.get(reverse("core:select2", args=["patient"]), {"q": NID}).json()
    assert [row["id"] for row in data["results"]] == [known.pk]


def test_possible_duplicates_show_the_number_not_its_fingerprint(client, admin_a, known, tenant_a, branch_a):
    twin = make_patient(tenant_a, branch_a, name="Nasrin A.")
    with tenant_context(tenant_a):
        twin.nid = NID
        twin.save()
    client.force_login(admin_a)
    groups = client.get(reverse("patients:duplicates")).context["groups"]
    assert any(group["value"] == NID and len(group["patients"]) == 2 for group in groups)


def test_a_new_key_in_front_keeps_everything_readable_and_rotation_moves_to_it(known, settings):
    from cryptography.fernet import Fernet

    old = _raw("patients_patient", "nid", known.pk)
    settings.FIELD_ENCRYPTION_KEYS = [
        Fernet.generate_key().decode(),
        crypto._derived(b"hms-field-encryption").decode(),
    ]
    assert Patient._base_manager.get(pk=known.pk).nid == NID
    call_command("rotate_field_keys", verbosity=0)
    assert _raw("patients_patient", "nid", known.pk) != old
    settings.FIELD_ENCRYPTION_KEYS = settings.FIELD_ENCRYPTION_KEYS[:1]  # the old key gone
    assert Patient._base_manager.get(pk=known.pk).nid == NID


def test_a_changed_fingerprint_key_is_put_right_by_rotation(known, tenant_a, settings):
    settings.FIELD_DIGEST_KEY = "a-new-fingerprint-key"
    with tenant_context(tenant_a):
        assert not Patient.objects.search(NID).exists()
        call_command("rotate_field_keys", verbosity=0)
        assert Patient.objects.search(NID).get() == known


def test_without_the_right_key_reading_fails_loudly(known, settings):
    from cryptography.fernet import Fernet

    settings.FIELD_ENCRYPTION_KEYS = [Fernet.generate_key().decode()]
    with pytest.raises(crypto.DecryptionError):
        Patient._base_manager.get(pk=known.pk)


def test_the_audit_trail_never_holds_the_number(known, tenant_a, client, admin_a):
    with tenant_context(tenant_a):
        known.nid = "2000111222333"
        known.save()
    text = str(list(AuditEntry.objects.values_list("changes", flat=True)))
    assert NID not in text and "2000111222333" not in text and "BX0123456" not in text
    change = AuditEntry.objects.filter(model="patients.patient", action="update").latest("at")
    assert change.changes["nid"] == ["•••", "•••"]


def test_a_deleted_row_comes_back_with_its_number(tenant_a):
    from datetime import date

    from apps.bloodbank.models import Donor

    with tenant_context(tenant_a):
        donor = Donor.objects.create(
            tenant=tenant_a,
            full_name="Karim Uddin",
            gender="male",
            date_of_birth=date(1990, 1, 1),
            phone="01711",
            nid=NID,
        )
        pk = donor.pk
        donor.delete()
        gone = AuditEntry.objects.get(model="bloodbank.donor", object_id=str(pk), action="delete")
        assert NID not in str(gone.changes) and gone.changes["row"]["fields"]["nid"].startswith("fernet:")
        capture.restore(gone)
        assert Donor.objects.get(pk=pk).nid == NID
    assert _raw("bloodbank_donor", "nid", pk).startswith("fernet:")


def test_the_entry_page_shows_dots_for_a_stored_token(client, admin_a, tenant_a, branch_a):
    from apps.hrm.models import Employee

    client.force_login(admin_a)
    entry = AuditEntry.objects.create(
        tenant=tenant_a,
        action="delete",
        model="hrm.employee",
        object_id="1",
        object_repr="Somebody",
        changes={"row": {"model": "hrm.employee", "pk": 1, "fields": {"nid": crypto.encrypt(NID)}}},
    )
    page = client.get(reverse("audit:entry", args=[entry.pk])).content.decode()
    assert "•••" in page and "fernet:" not in page and NID not in page
    assert Employee  # the kind still exists, so its label is used


def test_the_migration_helper_encrypts_plain_rows_and_back(known):
    Patient._base_manager.filter(pk=known.pk).update(nid=crypto.models.Value("1234"), nid_digest="")
    assert _raw("patients_patient", "nid", known.pk) == "1234"
    crypto.rewrite(Patient, ["nid"])
    assert _raw("patients_patient", "nid", known.pk).startswith("fernet:")
    assert Patient._base_manager.get(pk=known.pk).nid_digest == crypto.digest("1234")
    crypto.rewrite(Patient, ["nid"], how=crypto.decrypt)
    assert _raw("patients_patient", "nid", known.pk) == "1234"


def test_empty_stays_empty_so_blank_checks_still_work(tenant_a, branch_a):
    patient = make_patient(tenant_a, branch_a, name="No Number")
    assert _raw("patients_patient", "nid", patient.pk) == ""
    assert Patient._base_manager.filter(pk=patient.pk, nid="").exists()
    assert patient.nid_digest == ""


def test_the_form_field_is_a_single_line_with_the_limit():
    field = Patient._meta.get_field("nid").formfield()
    assert field.max_length == 30 and field.widget.__class__.__name__ == "TextInput"


def test_a_webhook_secret_is_stored_encrypted_and_still_signs(tenant_a):
    from apps.api import hooks
    from apps.api.models import Webhook

    secret = hooks.new_secret()
    with tenant_context(tenant_a):
        hook = Webhook.objects.create(
            tenant=tenant_a, name="Lab", url="https://example.com/in", events=[], secret=secret
        )
    assert secret not in _raw("api_webhook", "secret", hook.pk)
    assert Webhook._base_manager.get(pk=hook.pk).secret == secret


def test_production_without_keys_is_warned(settings):
    settings.DEBUG = False
    settings.FIELD_ENCRYPTION_KEYS = []
    settings.FIELD_DIGEST_KEY = ""
    assert [w.id for w in crypto.keys_are_set(None)] == ["hms.W001"]
    settings.FIELD_ENCRYPTION_KEYS = ["k"]
    settings.FIELD_DIGEST_KEY = "d"
    assert crypto.keys_are_set(None) == []


def test_the_patient_list_search_finds_the_whole_number(client, admin_a, known):
    client.force_login(admin_a)
    data = client.get(
        reverse("patients:data"), {"draw": 1, "start": 0, "length": 10, "search[value]": NID}
    ).json()
    assert data["recordsFiltered"] == 1
