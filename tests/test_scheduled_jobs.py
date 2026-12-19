"""The jobs that have to happen by themselves are on the schedule, and each runs per hospital."""

import importlib

from django.conf import settings
from django.utils.module_loading import import_string

import pytest

from apps.core.tenancy import get_current_tenant

pytestmark = pytest.mark.django_db


def test_every_scheduled_job_is_a_task_that_exists():
    for name, entry in settings.CELERY_BEAT_SCHEDULE.items():
        task = import_string(entry["task"])
        assert hasattr(task, "delay"), name
        assert task.name == entry["task"], name


@pytest.mark.parametrize(
    "task",
    [
        "apps.ipd.tasks.post_ipd_charges",
        "apps.bloodbank.tasks.tidy_blood_bank",
        "apps.hrm.tasks.close_staff_accounts",
    ],
)
def test_the_nightly_jobs_are_on_the_schedule(task):
    assert task in {entry["task"] for entry in settings.CELERY_BEAT_SCHEDULE.values()}


@pytest.mark.parametrize(
    "task, target",
    [
        ("apps.ipd.tasks.post_ipd_charges", "apps.ipd.billing.post_for_tenant"),
        ("apps.bloodbank.tasks.tidy_blood_bank", "apps.bloodbank.bank.release_stale"),
        ("apps.hrm.tasks.close_staff_accounts", "apps.hrm.people.close_accounts"),
    ],
)
def test_each_job_gives_every_hospital_its_own_turn(task, target, tenant_a, tenant_b, monkeypatch):
    seen = []

    def record(tenant):
        seen.append((tenant.slug, get_current_tenant() == tenant))
        return (0, 0) if target.endswith("post_for_tenant") else 0

    module, name = target.rsplit(".", 1)
    monkeypatch.setattr(importlib.import_module(module), name, record)
    import_string(task)()
    assert (tenant_a.slug, True) in seen
    assert (tenant_b.slug, True) in seen


def test_the_jobs_run_for_real_on_hospitals_with_nothing_to_do(tenant_a, tenant_b):
    from apps.bloodbank.tasks import tidy_blood_bank
    from apps.hrm.tasks import close_staff_accounts
    from apps.ipd.tasks import post_ipd_charges

    night = post_ipd_charges()
    assert night[tenant_a.slug] == {"stays": 0, "charges": 0, "beds_released": 0}
    assert tidy_blood_bank()[tenant_b.slug] == 0
    assert close_staff_accounts()[tenant_a.slug] == 0
