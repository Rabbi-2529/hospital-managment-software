"""factory-boy factories: a hospital, its branch, staff and patients, made the real way.

Each goes through the same services the app uses (seeding, MRN numbering), so a test built
on them starts where a freshly provisioned hospital starts.

    hospital = TenantFactory()
    branch = BranchFactory(tenant=hospital)
    patient = PatientFactory(branch=branch)
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone

import factory

from apps.core.tenancy import tenant_context
from apps.tenants.models import Tenant


class TenantFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Tenant
        django_get_or_create = ("slug",)

    name = factory.Sequence(lambda n: f"Hospital {n}")
    slug = factory.Sequence(lambda n: f"hospital-{n}")
    paid_until = factory.LazyFunction(lambda: timezone.localdate() + timedelta(days=365))


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = get_user_model()

    tenant = factory.SubFactory(TenantFactory)
    email = factory.Sequence(lambda n: f"staff{n}@example.test")
    full_name = factory.Faker("name")

    @classmethod
    def _create(cls, model_class, *args, **kwargs):
        return model_class.objects.create_user(*args, password="factory-pass-123", **kwargs)


class BranchFactory(factory.Factory):
    """The main branch, with the starter master lists behind it."""

    class Meta:
        model = dict

    tenant = factory.SubFactory(TenantFactory)

    @classmethod
    def _create(cls, model_class, tenant):
        from apps.masters.services import ensure_default_masters, ensure_main_branch

        ensure_default_masters(tenant)
        return ensure_main_branch(tenant)


class PatientFactory(factory.Factory):
    class Meta:
        model = dict

    branch = factory.SubFactory(BranchFactory)
    full_name = factory.Faker("name")
    gender = factory.Iterator(["female", "male"])
    phone = factory.Sequence(lambda n: f"+88017{n:08d}")
    years = factory.Faker("random_int", min=1, max=90)

    @classmethod
    def _create(cls, model_class, branch, years, **fields):
        from apps.patients.services import register_patient

        with tenant_context(branch.tenant):
            return register_patient(
                tenant=branch.tenant,
                branch=branch,
                date_of_birth=timezone.localdate() - timedelta(days=365 * years + 30),
                **fields,
            )
