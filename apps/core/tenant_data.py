"""Everything one hospital owns: to hand it over, or to remove it for good.

"Owns" means: every row with a `tenant` key pointing at it (its own data, its staff, its
sign-in log, its audit trail), the rows of join tables that link those rows, and its folder of
uploaded files. Platform data (plans, the medicine register, ICD-10) is nobody's and stays.
"""

import io
import json
import shutil
import zipfile
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core import serializers
from django.db import connection, transaction
from django.utils import timezone

from apps.tenants.models import Tenant

#: Never handed over, even to the hospital itself.
SECRET_FIELDS = {"password", "key_hash", "secret", "token_hash", "otp_hash"}


def owned_models():
    """Models whose rows belong to a hospital through a `tenant` key, most dependent first."""
    found = []
    for model in apps.get_models(include_auto_created=False):
        field = next((f for f in model._meta.concrete_fields if f.name == "tenant"), None)
        if field is not None and field.related_model is Tenant:
            found.append(model)
    return found


def join_tables(owned):
    """(through model, the key that leads to an owned row) for every many-to-many of owned rows."""
    owned = set(owned)
    found = []
    for model in apps.get_models(include_auto_created=True):
        if not model._meta.auto_created:
            continue
        for field in model._meta.concrete_fields:
            if field.is_relation and field.related_model in owned:
                found.append((model, field.name))
                break
            if field.is_relation and field.related_model is Tenant:
                found.append((model, field.name))
                break
    return found


def _rows(model, tenant):
    return model._base_manager.filter(tenant=tenant)


def _through_rows(model, key, tenant):
    target = model._meta.get_field(key).related_model
    if target is Tenant:
        return model._base_manager.filter(**{key: tenant})
    return model._base_manager.filter(**{f"{key}__tenant": tenant})


def media_folder(tenant):
    return Path(settings.MEDIA_ROOT) / tenant.media_prefix


def counts(tenant):
    owned = owned_models()
    found = {model._meta.label: _rows(model, tenant).count() for model in owned}
    for model, key in join_tables(owned):
        found[model._meta.label] = _through_rows(model, key, tenant).count()
    return {label: n for label, n in found.items() if n}


# ------------------------------------------------------------------------------ export


def _clean(text):
    rows = json.loads(text)
    for row in rows:
        for name in SECRET_FIELDS & set(row["fields"]):
            row["fields"][name] = None
    return json.dumps(rows, ensure_ascii=False, indent=1)


def export(tenant, target):
    """Write one zip: a JSON file per kind of row, the uploaded files, and a list of what is in it."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    owned = owned_models()
    made = {}
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as box:
        box.writestr("data/tenants.tenant.json", _clean(serializers.serialize("json", [tenant])))
        sources = [(m, _rows(m, tenant)) for m in owned] + [
            (m, _through_rows(m, key, tenant)) for m, key in join_tables(owned)
        ]
        for model, rows in sources:
            rows = rows.order_by("pk")
            if not rows.exists():
                continue
            buffer = io.StringIO()
            serializers.serialize("json", rows.iterator(chunk_size=2000), stream=buffer)
            box.writestr(f"data/{model._meta.label_lower}.json", _clean(buffer.getvalue()))
            made[model._meta.label] = rows.count()
        files = 0
        folder = media_folder(tenant)
        if folder.is_dir():
            for path in sorted(folder.rglob("*")):
                if path.is_file():
                    box.write(path, f"files/{path.relative_to(folder).as_posix()}")
                    files += 1
        manifest = {
            "hospital": tenant.name,
            "slug": tenant.slug,
            "made_at": timezone.now().isoformat(),
            "rows": made,
            "files": files,
            "note": "Passwords and key digests are left out. Dates are UTC.",
        }
        box.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
    return manifest


# ------------------------------------------------------------------------------- purge


@transaction.atomic
def purge(tenant):
    """Delete every row the hospital owns, then the hospital, then its files. Cannot be undone.

    Rows are deleted table by table without loading them: the keys between them are checked
    by the database when the transaction commits, so a row of another hospital that still
    points here stops the whole purge instead of being left pointing at nothing.
    """
    owned = owned_models()
    removed = {}
    for model, key in join_tables(owned):
        n = _through_rows(model, key, tenant)._raw_delete(connection.alias)
        if n:
            removed[model._meta.label] = n
    if connection.vendor == "mysql":
        with connection.cursor() as cursor:
            cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
    try:
        for model in owned:
            n = _rows(model, tenant)._raw_delete(connection.alias)
            if n:
                removed[model._meta.label] = n
        Tenant.objects.filter(pk=tenant.pk)._raw_delete(connection.alias)
    finally:
        if connection.vendor == "mysql":
            with connection.cursor() as cursor:
                cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
    connection.check_constraints()
    folder = media_folder(tenant)
    transaction.on_commit(lambda: shutil.rmtree(folder, ignore_errors=True))
    return removed
