"""The tenancy core: scoping, auto-stamping and fail-closed behaviour."""

import pytest

from apps.core.models import TenantOwnedModel
from apps.core.tenancy import (
    TenantMissingError,
    bypass_tenant,
    get_current_tenant,
    tenant_context,
)
from tests.testapp.models import ArchivableNote, Note

pytestmark = pytest.mark.django_db


def test_save_without_an_active_tenant_raises(tenant_a):
    with pytest.raises(TenantMissingError):
        Note(title="orphan").save()


def test_save_stamps_the_current_tenant(tenant_a):
    with tenant_context(tenant_a):
        note = Note.objects.create(title="stamped")
    assert note.tenant_id == tenant_a.pk


def test_queries_are_scoped_to_the_current_tenant(two_tenants):
    tenant_a, tenant_b = two_tenants
    with tenant_context(tenant_a):
        Note.objects.create(title="a1")
        Note.objects.create(title="a2")
    with tenant_context(tenant_b):
        Note.objects.create(title="b1")

    with tenant_context(tenant_a):
        assert list(Note.objects.values_list("title", flat=True)) == ["a1", "a2"]
    with tenant_context(tenant_b):
        assert list(Note.objects.values_list("title", flat=True)) == ["b1"]


def test_no_active_tenant_means_no_rows(two_tenants):
    tenant_a, _ = two_tenants
    with tenant_context(tenant_a):
        Note.objects.create(title="hidden")

    # Fails closed: forgetting to set a tenant returns nothing, never someone else's data.
    assert get_current_tenant() is None
    assert Note.objects.count() == 0
    assert list(Note.objects.all()) == []


def test_other_tenants_rows_are_invisible_by_pk(two_tenants):
    tenant_a, tenant_b = two_tenants
    with tenant_context(tenant_a):
        note = Note.objects.create(title="a-only")

    with tenant_context(tenant_b):
        with pytest.raises(Note.DoesNotExist):
            Note.objects.get(pk=note.pk)
        assert Note.objects.filter(pk=note.pk).first() is None


def test_bypass_sees_every_tenant(two_tenants):
    tenant_a, tenant_b = two_tenants
    with tenant_context(tenant_a):
        Note.objects.create(title="a1")
    with tenant_context(tenant_b):
        Note.objects.create(title="b1")

    with bypass_tenant():
        assert Note.objects.count() == 2


def test_all_objects_is_unscoped(two_tenants):
    tenant_a, tenant_b = two_tenants
    with tenant_context(tenant_a):
        Note.objects.create(title="a1")
    with tenant_context(tenant_b):
        Note.objects.create(title="b1")

    assert Note.all_objects.count() == 2


def test_tenant_context_restores_the_previous_tenant(two_tenants):
    tenant_a, tenant_b = two_tenants
    with tenant_context(tenant_a):
        assert get_current_tenant() == tenant_a
        with tenant_context(tenant_b):
            assert get_current_tenant() == tenant_b
        assert get_current_tenant() == tenant_a
    assert get_current_tenant() is None


def test_bypass_is_restored_after_the_block(tenant_a):
    with tenant_context(tenant_a):
        Note.objects.create(title="a1")
    with bypass_tenant():
        pass
    assert Note.objects.count() == 0  # scoping is back on


def test_explicit_tenant_is_not_overwritten(two_tenants):
    tenant_a, tenant_b = two_tenants
    with tenant_context(tenant_a):
        note = Note(title="explicit")
        note.tenant = tenant_b
        note.save()
    assert note.tenant_id == tenant_b.pk


def test_cascade_removes_only_that_tenants_rows(two_tenants):
    tenant_a, tenant_b = two_tenants
    with tenant_context(tenant_a):
        Note.objects.create(title="a1")
    with tenant_context(tenant_b):
        Note.objects.create(title="b1")

    tenant_a.delete()
    assert Note.all_objects.count() == 1
    with tenant_context(tenant_b):
        assert Note.objects.count() == 1


class TestSoftDelete:
    def test_delete_marks_instead_of_removing(self, tenant_a):
        with tenant_context(tenant_a):
            note = ArchivableNote.objects.create(title="keep me")
            note.delete()

            assert ArchivableNote.objects.count() == 1
            assert ArchivableNote.objects.alive().count() == 0
            note.refresh_from_db()
            assert note.is_deleted is True
            assert note.deleted_at is not None

    def test_restore_brings_it_back(self, tenant_a):
        with tenant_context(tenant_a):
            note = ArchivableNote.objects.create(title="oops")
            note.delete()
            note.restore()

            assert ArchivableNote.objects.alive().count() == 1
            assert note.deleted_at is None

    def test_hard_delete_really_removes(self, tenant_a):
        with tenant_context(tenant_a):
            note = ArchivableNote.objects.create(title="gone")
            note.delete(hard=True)
            assert ArchivableNote.objects.count() == 0


def test_tenant_owned_models_declare_both_managers():
    """A subclass must not shadow `objects` with an unscoped manager."""
    for model in TenantOwnedModel.__subclasses__():
        if model._meta.abstract:
            continue
        assert isinstance(model.objects, type(Note.objects)), model._meta.label
