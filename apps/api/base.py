"""What every endpoint does before and after its own work.

The hospital comes from the token and from nowhere else: not from the address, not from a
parameter, and not from whoever is signed in to the website in the same browser. `HospitalView`
forgets the website's hospital first, and the authenticator enters the token's. With neither,
the managers find nothing.
"""

import time

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.translation import gettext_lazy as _

from rest_framework import exceptions, status
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.filters import OrderingFilter
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import BasePermission
from rest_framework.throttling import BaseThrottle

from apps.accounts.models import User
from apps.core.tenancy import reset_current_tenant, set_current_tenant
from apps.core.throttle import address_of, count

from . import keys

READING = ("GET", "HEAD", "OPTIONS")


# ------------------------------------------------------------------------ who it is


class HospitalAuthentication(BaseAuthentication):
    """`Authorization: Bearer <key or access token>`."""

    def authenticate(self, request):
        words = get_authorization_header(request).split()
        if not words or words[0].lower() != b"bearer":
            return None
        refused = exceptions.AuthenticationFailed(_("That key or token is not good, or not any more."))
        if len(words) != 2:
            raise refused
        try:
            secret = words[1].decode("ascii")
            find = keys.holder_of if secret.startswith(f"{keys.KEY}_") else keys.user_of
            holder = find(secret, address_of(request)[:45])
        except (UnicodeDecodeError, keys.NotKnown) as exc:
            raise refused from exc
        # Undone by `HospitalView.dispatch`, whatever happens in between.
        set_current_tenant(holder.tenant)
        request.hospital = request._request.tenant = holder.tenant
        return holder, getattr(holder, "key", None) or holder.api_session

    def authenticate_header(self, request):
        return 'Bearer realm="api"'


class HospitalOpen(BasePermission):
    """Signed in, and the hospital's subscription lets it do this."""

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        refuse_if_closed(request.hospital, request.method)
        return True


def refuse_if_closed(tenant, method="GET"):
    if tenant.is_locked:
        raise exceptions.PermissionDenied(_("This hospital's account is not open."), "hospital_locked")
    if not tenant.can("api"):
        raise exceptions.PermissionDenied(_("This hospital's plan has no API."), "not_in_plan")
    if tenant.is_read_only and method not in READING:
        raise exceptions.PermissionDenied(
            _("The subscription has run out, so records can be read but not changed."), "read_only"
        )


class MayDo(BasePermission):
    """Every action names its permission in `perms`. One that names none is closed."""

    def has_permission(self, request, view):
        if getattr(view, "action", None) is None:
            return True  # no such action: let it answer 405
        permission = view.perms.get(view.action)
        if permission is None or not request.user.has_perm(permission):
            raise exceptions.PermissionDenied(
                _("This key or account may not do that. It needs: %(what)s.") % {"what": permission or "-"},
                "not_allowed",
            )
        return True


# ------------------------------------------------------------------------ how often


class HospitalThrottle(BaseThrottle):
    """So many calls a minute for each key or person, and so many for the hospital together."""

    def allow_request(self, request, view):
        now = int(time.time())
        self.left = 60 - now % 60
        holder, most = request.user, settings.API_CALLS_PER_MINUTE
        if holder is None:  # the description, which anybody may read
            return count(f"api:open:{address_of(request)}:{now // 60}", 60) <= most
        key = getattr(holder, "key", None)
        who = f"key{key.pk}" if key else f"user{holder.pk}"
        place, minute = request.hospital.pk, now // 60
        mine = count(f"api:{place}:{who}:{minute}", 60)
        everybody = count(f"api:{place}:{minute}", 60)
        request._request.api_calls = (most, max(most - mine, 0), self.left)
        return mine <= most and everybody <= settings.API_HOSPITAL_CALLS_PER_MINUTE

    def wait(self):
        return self.left


# ---------------------------------------------------------------- what it looks like


class Refused(exceptions.APIException):
    """It was understood, and a rule of the hospital says no: that time has gone."""

    status_code = status.HTTP_409_CONFLICT
    default_code = "conflict"

    def __init__(self, problem, code=None, more=None):
        said = " ".join(problem.messages) if isinstance(problem, DjangoValidationError) else problem
        super().__init__(said, code)
        self.more = more or {}


def _fields(detail, prefix=""):
    """DRF's nested errors as {"lines.0.name": ["..."]}."""
    if isinstance(detail, dict):
        pairs = detail.items()
    elif isinstance(detail, list) and any(isinstance(part, (dict, list)) for part in detail):
        pairs = enumerate(detail)
    else:
        rows = detail if isinstance(detail, list) else [detail]
        return {prefix or "non_field_errors": [str(row) for row in rows]}
    found = {}
    for name, part in pairs:
        found |= _fields(part, f"{prefix}.{name}" if prefix else str(name))
    return found


def problem(code, message, **more):
    return {"error": {"code": code, "message": str(message), **more}}


def say_what_went_wrong(exc, context):
    """Every refusal in one shape: `{"error": {"code", "message", "fields"?}}`."""
    # Here and not above: DRF reads this file while it is still loading its own views.
    from rest_framework.views import exception_handler

    if isinstance(exc, DjangoValidationError):
        by_field = hasattr(exc, "error_dict")
        exc = exceptions.ValidationError(exc.message_dict if by_field else exc.messages)
        if by_field and "__all__" in exc.detail:
            exc.detail["non_field_errors"] = exc.detail.pop("__all__")
    response = exception_handler(exc, context)
    if response is None:
        return None
    if isinstance(exc, exceptions.ValidationError):
        fields = _fields(exc.detail)
        first = next(iter(fields.values()), [""])[0]
        only_general = list(fields) == ["non_field_errors"]
        message = first if only_general else _("Some of what was sent is not right.")
        response.data = problem("invalid", message, fields=fields)
    elif isinstance(exc, exceptions.APIException):
        response.data = problem(exc.get_codes(), exc.detail, **getattr(exc, "more", {}))
    elif response.status_code == 404:
        response.data = problem("not_found", _("There is nothing there."))
    else:
        response.data = problem("not_allowed", _("That is not allowed."))
    return response


class Pages(PageNumberPagination):
    page_size = 25
    page_size_query_param = "page_size"
    max_page_size = 100


class SteadyOrdering(OrderingFilter):
    """Always ends with the number of the row, or two rows of one day could swap pages."""

    def get_ordering(self, request, queryset, view):
        chosen = list(super().get_ordering(request, queryset, view) or ())
        return chosen if {"pk", "-pk", "id", "-id"} & set(chosen) else [*chosen, "pk"]


class HospitalView:
    """Goes in front of every DRF view here."""

    def dispatch(self, request, *args, **kwargs):
        before = set_current_tenant(None)
        request.tenant = None
        try:
            return super().dispatch(request, *args, **kwargs)
        finally:
            reset_current_tenant(before)

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        # Patients' records do not belong in anybody's cache.
        response["Cache-Control"] = "no-store"
        calls = getattr(request, "api_calls", None)
        if calls:
            response["X-RateLimit-Limit"], response["X-RateLimit-Remaining"] = calls[:2]
            response["X-RateLimit-Reset"] = calls[2]
        return response


def person(request):
    """Who to write down as having done it: the member of staff, or nobody for a system."""
    return request.user if isinstance(request.user, User) else None
