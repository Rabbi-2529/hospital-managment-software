"""How much of its plan a hospital is actually using.

Counters are looked up by model label rather than imported, because most of the models
they count (branches, beds, patients) arrive in later phases. A counter whose model does
not exist yet reports `None`, and the UI shows "--" rather than a confident zero.
"""

from django.apps import apps as django_apps

from apps.core.tenancy import tenant_context

#: name -> (model label, limit field on Plan). Order is the order shown in the UI.
COUNTERS = [
    ("users", "accounts.User", "max_users"),
    ("branches", "masters.Branch", "max_branches"),
    ("beds", "masters.Bed", "max_beds"),
    ("patients", "patients.Patient", "max_patients"),
]


def _count(label, tenant):
    try:
        model = django_apps.get_model(label)
    except LookupError:
        return None
    manager = model.objects
    with tenant_context(tenant):
        if label == "accounts.User":
            # User is tenancy-exempt, so its manager is unscoped -- filter explicitly.
            return manager.filter(tenant=tenant, is_active=True).count()
        return manager.filter(tenant=tenant).count()


def usage_for(tenant):
    """[{name, used, limit, percent, over}] -- `limit` 0 means unlimited."""
    rows = []
    for name, label, limit_field in COUNTERS:
        used = _count(label, tenant)
        limit = getattr(tenant.plan, limit_field, 0) if tenant.plan else 0
        percent = None
        if used is not None and limit:
            percent = min(100, round(used * 100 / limit))
        rows.append(
            {
                "name": name,
                "label": name.replace("_", " ").title(),
                "used": used,
                "limit": limit,
                "unlimited": not limit,
                "percent": percent,
                "over": bool(limit and used is not None and used > limit),
                "pending": used is None,
            }
        )
    return rows


def is_over_limit(tenant, name):
    for row in usage_for(tenant):
        if row["name"] == name:
            return row["over"]
    return False
