"""The cross-tenant isolation suite: every page, every list download, every job.

Hospital A is given at least one of everything the API lists. Hospital B's administrator,
who may open every page of their own hospital, then opens every page that takes no
argument, and every list's CSV download, and none of hospital A's names may be on any of
them. The API has its own sweep (`test_api.test_no_list_shows_one_hospital_anothers_records`),
every model's manager is checked in `test_tenant_coverage`, and files in `test_security`.
"""

import ast
from pathlib import Path

from django.urls import URLPattern, URLResolver, get_resolver, reverse

import pytest

from apps.core.datatables import BaseDataTableView
from apps.core.tenancy import tenant_context

from .test_api import everything  # noqa: F401
from .test_billing import desk  # noqa: F401
from .test_ipd import admit, doctor, patient, signed_in_as, stay, wards  # noqa: F401
from .test_pharmacy import shop  # noqa: F401

pytestmark = pytest.mark.django_db

#: Not pages: signing out, the API (swept on its own), files, and the clock button.
SKIP_PREFIXES = ("api", "media", "accounts:logout", "hrm:check", "set_language", "javascript-catalog")


def _walk(patterns, prefix=""):
    for entry in patterns:
        if isinstance(entry, URLResolver):
            space = f"{prefix}{entry.namespace}:" if entry.namespace else prefix
            yield from _walk(entry.url_patterns, space)
        elif isinstance(entry, URLPattern) and entry.name:
            if entry.pattern.regex.groups == 0 and "^.*" not in str(entry.pattern):
                yield f"{prefix}{entry.name}", entry


def pages():
    found = {}
    for name, entry in _walk(get_resolver().url_patterns):
        if not name.startswith(SKIP_PREFIXES):
            found.setdefault(name, entry)
    return sorted(found.items())


def _is_table(entry):
    view = getattr(entry.callback, "view_class", None)
    return view is not None and issubclass(view, BaseDataTableView)


def test_no_page_shows_one_hospital_anothers_records(  # noqa: F811
    client, everything, admin_b, branch_b, tenant_a, patient  # noqa: F811
):
    with tenant_context(tenant_a):
        names = [patient.full_name, "Linen X", tenant_a.name]
    client.force_login(admin_b)
    opened, leaks, broken = 0, [], []
    for name, entry in pages():
        try:
            url = reverse(name)
        except Exception:
            continue
        for ask in (url, f"{url}?export=csv") if _is_table(entry) else (url,):
            response = client.get(ask)
            if response.status_code >= 500:
                broken.append(ask)
                continue
            opened += 1
            body = b"".join(response.streaming_content) if response.streaming else response.content
            text = body.decode("utf-8", errors="replace")
            leaks += [(ask, word) for word in names if word in text]
    assert opened > 150, "the sweep did not reach the pages"
    assert leaks == []
    assert broken == []


def test_the_sweep_would_see_a_leak(client, everything, admin_a, tenant_a, patient):  # noqa: F811
    """The same walk, signed in to hospital A, does find A's patient: the check can fail."""
    client.force_login(admin_a)
    text = client.get(reverse("patients:data")).content.decode()
    assert patient.full_name in text


def test_every_background_job_runs_one_hospital_at_a_time():
    """A Celery task has no hospital of its own: each must hand each hospital its own turn."""
    root = Path(__file__).resolve().parent.parent / "apps"
    found = 0
    for path in root.glob("*/tasks.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and any(
                getattr(d, "id", getattr(d, "attr", "")) in ("shared_task", "task")
                for d in node.decorator_list
            ):
                found += 1
                called = {
                    getattr(c.func, "id", getattr(c.func, "attr", ""))
                    for c in ast.walk(node)
                    if isinstance(c, ast.Call)
                }
                assert called & {"each_hospital", "call_command"}, f"{path.parent.name}.{node.name}"
    assert found >= 4


def test_each_hospital_runs_inside_that_hospital(tenant_a, tenant_b):
    from apps.core.jobs import each_hospital
    from apps.core.tenancy import get_current_tenant

    seen = each_hospital(lambda tenant: get_current_tenant() == tenant)
    assert seen[tenant_a.slug] is True and seen[tenant_b.slug] is True
