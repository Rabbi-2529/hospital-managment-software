"""Current-tenant context.

The active tenant lives in a ContextVar, so it is isolated per request, per thread and
per Celery task. `TenantMiddleware` sets it for web requests; background jobs and
management commands must wrap their work in `tenant_context(tenant)`.

The rule this module exists to enforce: code that forgets to scope a query gets **no
rows**, never another hospital's rows.
"""

from contextlib import contextmanager
from contextvars import ContextVar

_current_tenant: ContextVar = ContextVar("current_tenant", default=None)
_bypass: ContextVar = ContextVar("tenant_bypass", default=False)


class TenantMissingError(RuntimeError):
    """Raised when tenant-owned data is written without an active tenant."""


def get_current_tenant():
    return _current_tenant.get()


def set_current_tenant(tenant):
    """Set the active tenant. Returns a token for `reset_current_tenant`."""
    return _current_tenant.set(tenant)


def reset_current_tenant(token):
    _current_tenant.reset(token)


def is_tenant_bypassed():
    return _bypass.get()


def require_current_tenant():
    tenant = _current_tenant.get()
    if tenant is None:
        raise TenantMissingError("No active tenant in this context.")
    return tenant


@contextmanager
def tenant_context(tenant):
    """Run a block of code as `tenant`. Use this in Celery tasks and commands."""
    token = _current_tenant.set(tenant)
    try:
        yield tenant
    finally:
        _current_tenant.reset(token)


@contextmanager
def bypass_tenant():
    """See every tenant's rows at once.

    Platform-admin (`apps.platform`) and maintenance code only. A test asserts that no
    other module calls this or reaches for the unscoped manager.
    """
    token = _bypass.set(True)
    try:
        yield
    finally:
        _bypass.reset(token)
