"""The command palette's backend.

Each phase registers what it can find; the palette itself never changes. Providers are
called with the tenant already active, so they inherit tenant scoping for free.
"""

from collections.abc import Callable
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.http import JsonResponse

RESULTS_PER_PROVIDER = 5


@dataclass
class SearchProvider:
    key: str
    label: str
    icon: str
    search: Callable  # (term, request) -> iterable of {"title", "subtitle", "url"}
    permission: str = ""


REGISTRY: dict[str, SearchProvider] = {}


def register_search(key, label, search, icon="search", permission=""):
    REGISTRY[key] = SearchProvider(key=key, label=label, icon=icon, search=search, permission=permission)
    return REGISTRY[key]


def omnisearch_view(request):
    if not request.user.is_authenticated or getattr(request, "tenant", None) is None:
        raise PermissionDenied("Sign in to search.")

    term = (request.GET.get("q") or "").strip()
    groups = []
    if len(term) >= 2:
        for provider in REGISTRY.values():
            if provider.permission and not request.user.has_perm(provider.permission):
                continue
            items = list(provider.search(term, request))[:RESULTS_PER_PROVIDER]
            if items:
                groups.append(
                    {"key": provider.key, "label": provider.label, "icon": provider.icon, "items": items}
                )
    return JsonResponse({"query": term, "groups": groups})
