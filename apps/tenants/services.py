"""Creating a hospital, in one place.

Three callers need this and must not drift apart: the `provision_tenant` command, the
platform console, and self-serve signup on the public site. Phase 5's promise -- a
stranger signs up and lands in a working, branded hospital -- only holds if signup runs
exactly the same code the platform team does.
"""

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils.text import slugify

from apps.accounts.services import ensure_default_roles
from apps.bloodbank.bank import ensure_default_components
from apps.branding.services import get_site_identity, get_theme_setting
from apps.core.tenancy import tenant_context
from apps.hrm.people import ensure_default_leave_and_pay
from apps.inventory.assets import ensure_default_asset_categories
from apps.inventory.stock import ensure_default_storeroom
from apps.masters.services import ensure_default_masters, ensure_main_branch
from apps.pharmacy.stock import ensure_default_store
from apps.radiology.services import ensure_default_imaging
from apps.subscriptions.models import EventKind
from apps.subscriptions.services import log_event, start_trial
from apps.theatre.services import ensure_default_theatre

from .models import Tenant

RESERVED_SLUGS = {
    "portal",
    "www",
    "app",
    "api",
    "admin",
    "platform",
    "console",
    "mail",
    "smtp",
    "ftp",
    "static",
    "media",
    "docs",
    "help",
    "support",
    "status",
    "billing",
    "signup",
    "login",
    "register",
    "demo",
    "test",
    "staging",
    "dev",
}


class SlugUnavailable(ValueError):
    """The subdomain is taken, reserved, or not a usable hostname label."""


def normalise_slug(value):
    return slugify((value or "").strip())[:60]


def check_slug(value):
    """Raises `SlugUnavailable` with a message fit to show a stranger signing up."""
    slug = normalise_slug(value)
    if len(slug) < 3:
        raise SlugUnavailable("Use at least 3 letters or numbers.")
    if slug in RESERVED_SLUGS:
        raise SlugUnavailable("That address is reserved.")
    if Tenant.objects.filter(slug=slug).exists():
        raise SlugUnavailable("That address is already taken.")
    return slug


def suggest_slug(name):
    """A free slug near the hospital's name, for the signup form."""
    base = normalise_slug(name) or "hospital"
    candidate = base
    suffix = 2
    while Tenant.objects.filter(slug=candidate).exists() or candidate in RESERVED_SLUGS:
        candidate = f"{base}-{suffix}"[:60]
        suffix += 1
    return candidate


@transaction.atomic
def provision_hospital(
    *,
    name,
    slug=None,
    admin_email,
    admin_name="Hospital Administrator",
    admin_password=None,
    palette="clinical-teal",
    plan=None,
    trial_days=None,
    actor=None,
    phone="",
    address="",
):
    """Create a hospital that someone can sign in to and use straight away.

    Returns `(tenant, admin_user)`.
    """
    from apps.licensing.state import check_room

    User = get_user_model()
    slug = check_slug(slug or name)
    # A new hospital brings a main branch and an administrator: all three must fit the licence.
    for limit in ("hospitals", "branches", "users"):
        check_room(limit)

    if User.objects.filter(email__iexact=admin_email).exists():
        raise ValueError(f"{admin_email} is already in use.")

    tenant = Tenant.objects.create(
        name=name, slug=slug, email=admin_email, phone=phone, address=address, plan=plan
    )
    log_event(tenant, EventKind.CREATED, f"{name} created", actor=actor)

    with tenant_context(tenant):
        identity = get_site_identity(tenant)
        identity.site_name = name
        identity.save()

        setting = get_theme_setting(tenant)
        setting.builtin_key = palette
        setting.save()

        roles = ensure_default_roles(tenant)
        # A hospital should be able to register a patient the moment it signs in, which
        # means a branch, an MRN series and the finance lists have to exist already.
        ensure_default_masters(tenant)
        branch = ensure_main_branch(tenant)
        ensure_default_store(tenant, branch)
        # Only what the plan includes: a medicine shop gets no theatre and no blood
        # groups. `manage.py seed_masters` adds the rest when the plan grows.
        if tenant.includes("radiology"):
            ensure_default_imaging(tenant)
        if tenant.includes("emergency"):
            ensure_default_theatre(tenant, branch)
        if tenant.includes("inventory"):
            ensure_default_storeroom(tenant, branch)
            ensure_default_asset_categories(tenant)
        if tenant.includes("bloodbank"):
            ensure_default_components(tenant)
        if tenant.includes("hr"):
            ensure_default_leave_and_pay(tenant)

        admin = User.objects.create_user(
            email=admin_email, password=admin_password, full_name=admin_name, tenant=tenant
        )
        if not admin_password:
            admin.set_unusable_password()
            admin.save(update_fields=["password"])
        admin_role = next((r for r in roles if r.name == "Hospital Admin"), None)
        if admin_role:
            admin.roles.add(admin_role)

    if plan is not None or trial_days:
        # A trial can be granted without a plan (the platform team sometimes wants a
        # hospital up before the commercials are settled). What must not happen is a
        # hospital arriving with neither: that reads as "never activated" and locks the
        # people who just signed up out of the thing they signed up for.
        start_trial(tenant, plan=plan, days=trial_days, actor=actor)

    return tenant, admin
