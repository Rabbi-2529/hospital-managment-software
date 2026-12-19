"""System check: every hospital-data model must be tenant-owned.

This runs on `manage.py check` and in CI, alongside the stricter test in
tests/test_tenant_coverage.py. Catching it here means a developer who adds a plain
`models.Model` to a clinical app is told at once, not after a data leak.
"""

from django.apps import apps as django_apps
from django.conf import settings
from django.core.checks import Error, register


@register()
def tenant_ownership_check(app_configs, **kwargs):
    from .models import TenantOwnedModel

    errors = []
    local_labels = {label.rsplit(".", 1)[-1] for label in settings.LOCAL_APPS}
    exempt = set(settings.TENANCY_EXEMPT_MODELS)

    for model in django_apps.get_models():
        meta = model._meta
        if meta.app_label not in local_labels or meta.proxy:
            continue
        if meta.label in exempt:
            continue
        if not issubclass(model, TenantOwnedModel):
            errors.append(
                Error(
                    f"{meta.label} holds hospital data but does not inherit TenantOwnedModel.",
                    hint=(
                        "Inherit apps.core.models.TenantOwnedModel, or -- if this really is "
                        "data shared by every hospital -- add its label to "
                        "settings.TENANCY_EXEMPT_MODELS with a comment saying why."
                    ),
                    obj=model,
                    id="core.E001",
                )
            )
    return errors
