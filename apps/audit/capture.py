"""Writing the trail.

Every save and delete of the system's own models is compared with the row as it was loaded,
and what changed is written down with who did it and from where. A request names who that is;
a command or a job is written as the system.

What this does not see: `QuerySet.update()`, `bulk_create` and raw SQL, which bypass a model's
save. The system's own work goes through `save()`; where it does not (a stock ledger, the clock
machine's import, the books), the rows are themselves the record and are left out on purpose.
"""

import contextvars
import json
import logging
from contextlib import contextmanager
from datetime import date, datetime, time
from decimal import Decimal
from uuid import UUID

from django.conf import settings
from django.db import models
from django.db.models.signals import post_delete, post_init, post_save
from django.utils.translation import gettext as _

log = logging.getLogger(__name__)
_actor = contextvars.ContextVar("audit_actor", default=None)
_paused = contextvars.ContextVar("audit_paused", default=False)
#: Hospitals being deleted right now: their trail goes with them, so nothing more is written for it.
_going = contextvars.ContextVar("audit_going", default=frozenset())

#: Rows that are themselves a record, or a counter, or would drown the trail.
SKIP = {
    "audit.auditentry",
    "accounts.loginactivity",
    "accounting.journalentry",
    "accounting.journalline",
    "pharmacy.stockmove",
    "inventory.itemmove",
    "hrm.punch",
    "masters.documentseries",
    "notifications.message",
    "reports.reportdelivery",
    "api.webhookdelivery",
    "api.apirequest",
}
#: Never written down, only that they changed.
SECRET = ("password", "secret", "token", "api_key", "key_hash", "otp")
#: Bookkeeping, not anybody's decision.
QUIET = {"updated_at", "created_at", "last_login"}
#: The same person opening the same record again within this is not written twice.
SEEN_AGAIN = 10 * 60


# ------------------------------------------------------------------------------ who


class AuditMiddleware:
    """Remembers who is asking, and from where, for whatever this request saves."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _actor.set(request)
        try:
            return self.get_response(request)
        finally:
            _actor.reset(token)


def _who():
    request = _actor.get()
    if request is None:
        return None, "", None, ""
    from django.contrib.auth import get_user_model

    from apps.core.throttle import address_of

    user = getattr(request, "user", None)
    place, path = address_of(request), request.path[:300]
    if user is None or not user.is_authenticated:
        return None, "", place, path
    if not isinstance(user, get_user_model()):
        # An API key: a system calling, not a person. Named by the key.
        return None, f"API key: {getattr(user, 'full_name', '') or user}"[:200], place, path
    name = user.get_full_name() or user.email
    return user, f"{name} <{user.email}>"[:200], place, path


# --------------------------------------------------------------------------- values


def _plain(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if hasattr(value, "name") and hasattr(value, "storage"):  # a file
        return value.name or ""
    if isinstance(value, (list, dict)):
        return json.loads(json.dumps(value, default=str))
    return str(value)


def _secret(name):
    return any(word in name for word in SECRET)


def _encrypted(model):
    """{name: field} of the model's encrypted fields, and the fingerprints kept beside them."""
    from apps.core.crypto import encrypted_fields

    found = {}
    for field in encrypted_fields(model):
        found[field.attname] = field
        if field.digest_field:
            found[field.digest_field] = None
    return found


def _fields(instance):
    return [f for f in instance._meta.concrete_fields if f.attname not in QUIET]


def snapshot(instance):
    loaded = instance.__dict__
    return {f.attname: _plain(loaded[f.attname]) for f in _fields(instance) if f.attname in loaded}


def _label(model):
    return f"{model._meta.app_label}.{model._meta.model_name}"


def audited(model):
    local = {name.rsplit(".", 1)[-1] for name in settings.LOCAL_APPS}
    return (
        model._meta.app_label in local
        and not model._meta.abstract
        and not model._meta.proxy
        and _label(model) not in SKIP
        and _label(model) not in getattr(settings, "AUDIT_SKIP_MODELS", ())
    )


def _tenant_id(instance):
    if _label(type(instance)) == "tenants.tenant":
        return instance.pk
    if hasattr(instance, "tenant_id"):
        return instance.tenant_id
    from apps.core.tenancy import get_current_tenant

    tenant = get_current_tenant()
    return getattr(tenant, "pk", None)


def _name(instance):
    """What the row calls itself; a row made with a value of the wrong type may not manage it."""
    try:
        return str(instance)
    except Exception:
        return f"{instance._meta.verbose_name} #{instance.pk}"


def write(action, instance=None, *, model=None, object_id="", label="", changes=None, tenant_id=None):
    """Add one line to the trail. Never stops the work it records."""
    from .models import AuditEntry

    user, who, ip, path = _who()
    if instance is not None:
        model = _label(type(instance))
        object_id, label = str(instance.pk), _name(instance)
        tenant_id = _tenant_id(instance) if tenant_id is None else tenant_id
    try:
        AuditEntry.objects.create(
            tenant_id=tenant_id or None,
            user=user,
            who=who or "system",
            ip_address=ip if ip and ip != "unknown" else None,
            path=path,
            action=action,
            model=model or "",
            object_id=str(object_id)[:64],
            object_repr=str(label)[:200],
            changes=changes or {},
        )
    except Exception:
        if getattr(settings, "AUDIT_STRICT", False):
            raise
        log.exception("Could not write the audit trail for %s %s", model, object_id)


# -------------------------------------------------------------------------- signals


def _loaded(sender, instance, **kwargs):
    instance._audit_before = snapshot(instance) if instance.pk is not None else None


@contextmanager
def paused():
    """Write nothing while this runs: building demo data, a bulk import the system itself does."""
    token = _paused.set(True)
    try:
        yield
    finally:
        _paused.reset(token)


def _saved(sender, instance, created, raw=False, **kwargs):
    if raw or _paused.get():
        return
    now = snapshot(instance)
    before = getattr(instance, "_audit_before", None)
    # Encrypted values are kept encrypted for a reason: the trail says only that they changed.
    hidden = _encrypted(type(instance))
    if created or before is None:
        changes = {
            k: ("•••" if _secret(k) or k in hidden else v)
            for k, v in now.items()
            if v not in (None, "", [], {})
        }
        write("create", instance, changes=changes)
    else:
        changes = {}
        for key, value in now.items():
            if key in before and before[key] != value:
                changes[key] = ["•••", "•••"] if _secret(key) or key in hidden else [before[key], value]
        if changes:
            write("update", instance, changes=changes)
    instance._audit_before = now


def _tenant_going(sender, instance, **kwargs):
    _going.set(_going.get() | {instance.pk})


def _deleted(sender, instance, **kwargs):
    if _paused.get():
        return
    tenant_id = _tenant_id(instance)
    if tenant_id is not None and tenant_id in _going.get():
        if _label(type(instance)) == "tenants.tenant":
            # The hospital itself: written for the platform, which outlives it.
            write("delete", model="tenants.tenant", object_id=instance.pk, label=_name(instance), tenant_id=0)
            _going.set(_going.get() - {instance.pk})
        return
    from django.core import serializers

    from apps.core.crypto import encrypt

    row = json.loads(serializers.serialize("json", [instance]))[0]
    encrypted = _encrypted(type(instance))
    for key in list(row["fields"]):
        if encrypted.get(key) is not None:
            # Kept as its token, so "Put it back" restores it and the trail never holds it in the clear.
            row["fields"][key] = encrypt(row["fields"][key])
        elif _secret(key):
            row["fields"][key] = None
    write("delete", instance, changes={"row": row})


def connect():
    from django.apps import apps

    for model in apps.get_models():
        if audited(model):
            uid = _label(model)
            post_init.connect(_loaded, sender=model, weak=False, dispatch_uid=f"audit-init-{uid}")
            post_save.connect(_saved, sender=model, weak=False, dispatch_uid=f"audit-save-{uid}")
            post_delete.connect(_deleted, sender=model, weak=False, dispatch_uid=f"audit-delete-{uid}")
    from django.db.models.signals import pre_delete

    pre_delete.connect(
        _tenant_going, sender=apps.get_model("tenants", "Tenant"), dispatch_uid="audit-tenant-going"
    )


# ------------------------------------------------------------------- looking, taking


def saw(request, instance):
    """Somebody opened a record. The same person opening it again soon is not written twice."""
    from datetime import timedelta

    from django.contrib.auth import get_user_model
    from django.utils import timezone

    from .models import AuditEntry

    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or not isinstance(user, get_user_model()):
        return
    lately = AuditEntry.objects.filter(
        model=_label(type(instance)),
        object_id=str(instance.pk),
        action="view",
        user=user,
        at__gte=timezone.now() - timedelta(seconds=SEEN_AGAIN),
    )
    if not lately.exists():
        write("view", instance)


def took(request, what, label, tenant=None):
    """Somebody downloaded something: a report, an export."""
    write("export", model=what, label=label, tenant_id=getattr(tenant, "pk", None))


def restore(entry, actor=None):
    """Put back a row that was deleted, as it was. Raises ValueError when it cannot be."""
    from django.core import serializers
    from django.db import IntegrityError, transaction

    row = (entry.changes or {}).get("row")
    if entry.action != "delete" or not row:
        raise ValueError(_("Only a deleted row can be put back."))
    try:
        with transaction.atomic():
            for found in serializers.deserialize("json", json.dumps([row])):
                model = type(found.object)
                if model._base_manager.filter(pk=found.object.pk).exists():
                    raise ValueError(_("It is already back."))
                found.save()
                write("restore", found.object, changes={"from": entry.pk})
                return found.object
    except (IntegrityError, models.ObjectDoesNotExist) as exc:
        raise ValueError(_("What it belonged to is gone too. Put that back first.")) from exc
    raise ValueError(_("Nothing to put back."))
