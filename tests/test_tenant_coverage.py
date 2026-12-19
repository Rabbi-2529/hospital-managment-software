"""Guards that keep tenancy airtight as the project grows.

These are deliberately structural: they fail the build the moment somebody adds a model
or a query that could leak across hospitals, instead of waiting for a bug report.
"""

from pathlib import Path

from django.apps import apps as django_apps
from django.conf import settings
from django.core.management import call_command

import pytest

from apps.core.models import TenantManager, TenantOwnedModel

APPS_DIR = Path(settings.BASE_DIR) / "apps"

# Modules allowed to reach past tenant scoping, and why.
ALL_OBJECTS_ALLOWED = {
    "core/models.py",  # declares it
    "platform/",  # the platform console is the one legitimate consumer
}
BYPASS_ALLOWED = {
    "core/tenancy.py",  # declares it
    "platform/",
}

# Tenant-owned models permitted a globally unique field. Should stay empty: on a
# multi-tenant install, "unique" nearly always means "unique within one hospital".
GLOBAL_UNIQUE_EXEMPT: set[str] = set()


def _local_app_labels():
    return {label.rsplit(".", 1)[-1] for label in settings.LOCAL_APPS}


def _concrete_tenant_models():
    return [
        m
        for m in django_apps.get_models()
        if issubclass(m, TenantOwnedModel) and not m._meta.abstract and not m._meta.proxy
    ]


def _python_files():
    return [p for p in APPS_DIR.rglob("*.py") if "migrations" not in p.parts]


def _relative(path):
    return path.relative_to(APPS_DIR).as_posix()


def _is_allowed(rel_path, allowed):
    return any(rel_path == entry or rel_path.startswith(entry) for entry in allowed)


def test_every_hospital_model_is_tenant_owned():
    """A plain models.Model in a business app is a data leak waiting to happen."""
    offenders = []
    local_labels = _local_app_labels()
    exempt = set(settings.TENANCY_EXEMPT_MODELS)

    for model in django_apps.get_models():
        meta = model._meta
        if meta.app_label not in local_labels or meta.proxy or meta.label in exempt:
            continue
        if not issubclass(model, TenantOwnedModel):
            offenders.append(meta.label)

    assert not offenders, (
        f"These models hold hospital data but are not TenantOwnedModel: {offenders}. "
        f"Inherit it, or add the label to settings.TENANCY_EXEMPT_MODELS with a reason."
    )


def test_django_system_checks_pass():
    call_command("check", "--fail-level", "WARNING")


@pytest.mark.parametrize("model", _concrete_tenant_models(), ids=lambda m: m._meta.label)
def test_tenant_field_is_configured_correctly(model):
    field = model._meta.get_field("tenant")
    assert field.editable is False, f"{model._meta.label}.tenant must not be user-editable"
    assert field.remote_field.on_delete.__name__ == "CASCADE"
    assert field.null is False


@pytest.mark.parametrize("model", _concrete_tenant_models(), ids=lambda m: m._meta.label)
def test_default_manager_is_tenant_scoped(model):
    assert isinstance(model._default_manager, TenantManager), (
        f"{model._meta.label}._default_manager is not tenant-scoped -- admin, forms and "
        f"related lookups would see every hospital's rows."
    )


@pytest.mark.parametrize("model", _concrete_tenant_models(), ids=lambda m: m._meta.label)
def test_uniqueness_is_scoped_to_the_tenant(model):
    """MRN, invoice no, employee code: unique *within* a hospital, not across the install."""
    label = model._meta.label
    if label in GLOBAL_UNIQUE_EXEMPT:
        pytest.skip("explicitly exempt")

    # A OneToOneField is allowed to be globally unique: the row it points at already
    # determines the hospital, so "one profile per user" carries no cross-tenant risk.
    bad_fields = [
        f.name for f in model._meta.local_fields if f.unique and not f.primary_key and not f.one_to_one
    ]
    assert not bad_fields, (
        f"{label} has globally unique field(s) {bad_fields}. Two hospitals must be able to "
        f"use the same code. Replace unique=True with a UniqueConstraint on "
        f"('tenant', <field>)."
    )

    for constraint in model._meta.constraints:
        fields = getattr(constraint, "fields", None)
        if fields and "tenant" not in fields:
            raise AssertionError(f"{label}.{constraint.name} is unique on {list(fields)} without 'tenant'.")

    for group in model._meta.unique_together:
        assert "tenant" in group, f"{label} unique_together {group} is missing 'tenant'."


def test_all_objects_is_not_used_outside_core_and_platform():
    offenders = [
        _relative(p)
        for p in _python_files()
        if "all_objects" in p.read_text(encoding="utf-8")
        and not _is_allowed(_relative(p), ALL_OBJECTS_ALLOWED)
    ]
    assert not offenders, (
        f"`all_objects` bypasses tenant scoping and is used in: {offenders}. "
        f"Use `objects`, or move the code into apps/platform/."
    )


def test_bypass_tenant_is_not_used_outside_core_and_platform():
    offenders = [
        _relative(p)
        for p in _python_files()
        if "bypass_tenant" in p.read_text(encoding="utf-8") and not _is_allowed(_relative(p), BYPASS_ALLOWED)
    ]
    assert not offenders, f"`bypass_tenant()` is used outside the platform console: {offenders}."


def test_every_select2_source_is_tenant_filtered():
    """Regression guard.

    `accounts.User` is on TENANCY_EXEMPT_MODELS, so `User.objects` is unscoped. The
    Select2 endpoint used it directly and served one hospital's staff list to another.
    Any source whose model carries a tenant must be filtered by it.
    """
    from apps.core.select2 import REGISTRY

    assert REGISTRY, "no Select2 sources registered -- this guard would pass vacuously"

    unfiltered = []
    for key, source in REGISTRY.items():
        has_tenant = any(f.name == "tenant" for f in source.model._meta.get_fields())
        if not has_tenant and not source.global_reference:
            unfiltered.append(f"{key} ({source.model._meta.label} has no tenant field)")
    assert not unfiltered, (
        f"These Select2 sources expose models with no tenant column, so results cannot be "
        f"scoped: {unfiltered}. If the model really is a catalogue shared by every "
        f"hospital, say so with global_reference=True and write down why."
    )


@pytest.mark.django_db
def test_select2_queryset_filters_by_the_active_tenant():
    """Proves the filter is actually applied, not just that a tenant field exists."""
    from django.contrib.auth import get_user_model

    from apps.core.select2 import REGISTRY
    from apps.tenants.models import Tenant

    User = get_user_model()
    left = Tenant.objects.create(name="Left Hospital", slug="left")
    right = Tenant.objects.create(name="Right Hospital", slug="right")
    User.objects.create_user(
        email="l@left.test", password="x-long-pass-1", full_name="Left Person", tenant=left
    )
    User.objects.create_user(
        email="r@right.test", password="x-long-pass-1", full_name="Right Person", tenant=right
    )

    class FakeRequest:
        tenant = left

    for key, source in REGISTRY.items():
        rows = list(source.queryset(FakeRequest()))
        strays = [r for r in rows if getattr(r, "tenant_id", left.pk) != left.pk]
        assert not strays, f"Select2 source '{key}' returned rows from another hospital."


def _descendants(cls):
    for sub in cls.__subclasses__():
        yield sub
        yield from _descendants(sub)


def test_datatable_views_declare_a_permission():
    """A list endpoint with no permission check is readable by any signed-in user.

    Walks the whole tree below `BaseDataTableView`, so the platform console's tables are
    held to the same rule as the hospital ones. A view may satisfy this either with a
    `permission_required`, or -- where the permission depends on what the URL is asking
    for, as the registry-driven master lists do -- by overriding `check_permission`
    itself. What is not allowed is neither.
    """
    import importlib
    import pkgutil

    from apps.core.datatables import BaseDataTableView

    for module in pkgutil.iter_modules([str(APPS_DIR)]):
        for name in ("views", "tables"):
            try:
                importlib.import_module(f"apps.{module.name}.{name}")
            except ModuleNotFoundError:
                continue

    # The abstract bases themselves carry no permission, by design.
    bases = {"ServerSideDataTableView", "PlatformDataTableView"}
    missing = []
    for view in _descendants(BaseDataTableView):
        if view.__name__ in bases:
            continue
        declares = bool(getattr(view, "permission_required", None))
        decides = view.check_permission is not BaseDataTableView.check_permission
        if not declares and not decides:
            missing.append(view.__name__)
    assert not missing, f"These table endpoints have no permission check: {missing}."
