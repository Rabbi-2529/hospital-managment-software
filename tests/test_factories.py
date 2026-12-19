import pytest

from apps.core.tenancy import tenant_context
from apps.patients.models import Patient

from .factories import BranchFactory, PatientFactory, UserFactory

pytestmark = pytest.mark.django_db


def test_factories_make_a_working_hospital():
    branch = BranchFactory()
    people = PatientFactory.create_batch(3, branch=branch)
    staff = UserFactory(tenant=branch.tenant)
    with tenant_context(branch.tenant):
        assert Patient.objects.count() == 3
        assert len({p.mrn for p in people}) == 3
    assert staff.tenant == branch.tenant and staff.check_password("factory-pass-123")
