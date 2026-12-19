from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone

import pytest

from apps.core.tenancy import tenant_context
from apps.tenants.models import Tenant

#: Fixtures represent hospitals that are up and running: from Phase 1 a tenant with no
#: trial and no paid period reads as "awaiting activation" and is locked out of
#: everything but its billing screen, which is not what most tests are about. Tests that
#: care about the subscription set their own dates.
PAID_UNTIL = timezone.localdate() + timedelta(days=365)


@pytest.fixture
def tenant_a(db):
    return Tenant.objects.create(name="Alpha General Hospital", slug="alpha", paid_until=PAID_UNTIL)


@pytest.fixture
def tenant_b(db):
    return Tenant.objects.create(name="Beta Medical Centre", slug="beta", paid_until=PAID_UNTIL)


@pytest.fixture
def pending_tenant(db):
    """A hospital created but never activated -- no trial, no paid period."""
    return Tenant.objects.create(name="Pending Hospital", slug="pending")


@pytest.fixture
def two_tenants(tenant_a, tenant_b):
    """The pair every isolation test runs against."""
    return tenant_a, tenant_b


@pytest.fixture
def user_a(tenant_a):
    return get_user_model().objects.create_user(
        email="admin@alpha.test", password="alpha-pass-123", full_name="Alpha Admin", tenant=tenant_a
    )


@pytest.fixture
def user_b(tenant_b):
    return get_user_model().objects.create_user(
        email="admin@beta.test", password="beta-pass-123", full_name="Beta Admin", tenant=tenant_b
    )


@pytest.fixture
def platform_user(db):
    return get_user_model().objects.create_superuser(
        email="owner@platform.test", password="platform-pass-123", full_name="Platform Owner"
    )


@pytest.fixture
def as_tenant():
    """Usage: `with as_tenant(tenant_a): ...`"""
    return tenant_context


@pytest.fixture
def admin_a(tenant_a, user_a):
    """A hospital administrator: every permission inside tenant_a, none outside it."""
    from apps.accounts.services import ensure_default_roles

    roles = ensure_default_roles(tenant_a)
    admin_role = next(r for r in roles if r.name == "Hospital Admin")
    user_a.roles.add(admin_role)
    user_a.refresh_from_db()
    return user_a


@pytest.fixture
def admin_b(tenant_b, user_b):
    from apps.accounts.services import ensure_default_roles

    roles = ensure_default_roles(tenant_b)
    admin_role = next(r for r in roles if r.name == "Hospital Admin")
    user_b.roles.add(admin_role)
    user_b.refresh_from_db()
    return user_b


@pytest.fixture
def grant():
    """grant(user, "accounts.view_user") -- attach individual permissions via a role."""
    from django.contrib.auth.models import Permission

    from apps.accounts.models import Role
    from apps.core.tenancy import tenant_context

    def _grant(user, *perms):
        with tenant_context(user.tenant):
            role, _created = Role.objects.get_or_create(tenant=user.tenant, name="Test role")
            for perm in perms:
                app_label, codename = perm.split(".")
                role.permissions.add(
                    Permission.objects.get(content_type__app_label=app_label, codename=codename)
                )
            user.roles.add(role)
        if hasattr(user, "_role_perm_cache"):
            del user._role_perm_cache
        return user

    return _grant


@pytest.fixture
def branch_a(tenant_a):
    """The main branch of hospital A, with the starter master lists behind it.

    Patients need a branch and an MRN series, so almost every clinical test wants
    this; going through the real seeding keeps the tests honest about what a freshly
    provisioned hospital actually has.
    """
    from apps.masters.services import ensure_default_masters, ensure_main_branch

    ensure_default_masters(tenant_a)
    return ensure_main_branch(tenant_a)


@pytest.fixture
def branch_b(tenant_b):
    from apps.masters.services import ensure_default_masters, ensure_main_branch

    ensure_default_masters(tenant_b)
    return ensure_main_branch(tenant_b)
