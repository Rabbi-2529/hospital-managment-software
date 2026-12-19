"""Doing one thing for every hospital, without one of them stopping the rest."""

import logging

from apps.core.tenancy import tenant_context
from apps.tenants.models import Tenant

log = logging.getLogger(__name__)


def each_hospital(function, slug=None):
    """{slug: what it returned}, or None where it broke. A hospital that is locked is left out."""
    found = {}
    rows = Tenant.objects.filter(is_active=True, **({"slug": slug} if slug else {}))
    for tenant in rows:
        if tenant.is_locked:
            continue
        try:
            with tenant_context(tenant):
                found[tenant.slug] = function(tenant)
        except Exception:
            log.exception("%s broke for %s", function.__name__, tenant.slug)
            found[tenant.slug] = None
    return found
