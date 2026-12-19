"""One AJAX endpoint behind every Select2 box in the project.

Models opt in through `register_select2`, so the endpoint can never be pointed at an
arbitrary table. Results come from the model's tenant-scoped manager and are additionally
gated by a permission.

    register_select2(
        "patient",
        model=Patient,
        search_fields=["mrn", "full_name", "phone"],
        label=lambda p: f"{p.mrn} - {p.full_name}",
        permission="patients.view_patient",
    )
"""

from collections.abc import Callable
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404, JsonResponse

PAGE_SIZE = 20


@dataclass
class Select2Source:
    key: str
    model: type
    search_fields: list
    label: Callable
    permission: str = ""
    subtitle: Callable = None
    #: Extra fields for the page to use on selection, as a dict. Optional.
    extra: Callable = None
    #: `exact(term)` -> a Q for a whole-value match, ORed in. For an encrypted field, whose
    #: fingerprint can be matched but whose text cannot be searched for a part.
    exact: Callable = None
    min_length: int = 0
    order_by: tuple = ()
    #: Set only for reference data that is the same for every hospital and public by
    #: nature -- ICD-10, for one. It is an explicit opt-out from the tenant filter, so
    #: that the guard in tests/test_tenant_coverage.py keeps catching the accidents it
    #: was written for while a deliberate shared catalogue can still be offered.
    global_reference: bool = False

    def queryset(self, request):
        queryset = self.model.objects.all()
        # Belt and braces. For a TenantOwnedModel the manager has already scoped this,
        # but models on settings.TENANCY_EXEMPT_MODELS -- accounts.User above all --
        # have an ordinary unscoped manager, and `User.objects.all()` here handed one
        # hospital's admin the staff list of every other hospital. Any model reachable
        # from this endpoint that carries a tenant gets filtered, exempt or not.
        if any(f.name == "tenant" for f in self.model._meta.get_fields()):
            queryset = queryset.filter(tenant=getattr(request, "tenant", None))
        elif not self.global_reference:
            # No tenant column and not declared global: fail closed rather than serve
            # whatever the model happens to hold.
            return queryset.none()
        if self.order_by:
            queryset = queryset.order_by(*self.order_by)
        return queryset


REGISTRY: dict[str, Select2Source] = {}


def register_select2(key, model, search_fields, label, **kwargs):
    REGISTRY[key] = Select2Source(key=key, model=model, search_fields=search_fields, label=label, **kwargs)
    return REGISTRY[key]


def select2_view(request, key):
    source = REGISTRY.get(key)
    if source is None:
        raise Http404("No such Select2 source.")
    if not request.user.is_authenticated or getattr(request, "tenant", None) is None:
        raise PermissionDenied("Sign in to search.")
    if source.permission and not request.user.has_perm(source.permission):
        raise PermissionDenied("You cannot search this list.")

    term = (request.GET.get("q") or "").strip()
    if len(term) < source.min_length:
        return JsonResponse({"results": [], "pagination": {"more": False}})

    queryset = source.queryset(request)
    if term:
        condition = Q()
        for field in source.search_fields:
            condition |= Q(**{f"{field}__icontains": term})
        if source.exact is not None:
            condition |= source.exact(term)
        queryset = queryset.filter(condition)

    try:
        page = max(1, int(request.GET.get("page", 1)))
    except ValueError:
        page = 1
    start = (page - 1) * PAGE_SIZE
    window = list(queryset[start : start + PAGE_SIZE + 1])
    has_more = len(window) > PAGE_SIZE

    results = []
    for obj in window[:PAGE_SIZE]:
        item = {"id": obj.pk, "text": source.label(obj)}
        if source.subtitle:
            item["subtitle"] = source.subtitle(obj)
        if source.extra:
            item["extra"] = source.extra(obj)
        results.append(item)
    return JsonResponse({"results": results, "pagination": {"more": has_more}})
