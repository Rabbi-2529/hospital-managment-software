"""Making keys and tokens, and knowing whose they are.

A key names its hospital: `hms_<hospital>_<secret>`. That is how the right hospital is entered
before anything is looked up, so the look-up is scoped like any other. Changing the number in
a key only looks for the secret in a hospital that does not have it.
"""

import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

import jwt

from apps.core.tenancy import tenant_context
from apps.tenants.models import Tenant

from .models import ApiKey, ApiSession
from .scopes import permissions_of, scopes_for

KEY, REFRESH = "hms", "hmr"
ISSUER = "hms"
#: A row is not written to on every call, only when this much has gone by.
NOTE_EVERY = timedelta(minutes=5)


class NotKnown(Exception):
    """No such key or token, or not any more. Never says which."""


class KeyHolder:
    """Who is calling, when it is a system and not a person."""

    pk = id = None
    is_authenticated = is_active = True
    is_anonymous = is_superuser = is_platform_staff = False

    def __init__(self, key):
        self.key, self.tenant, self.tenant_id = key, key.tenant, key.tenant_id
        self.full_name = key.name
        self.permissions = permissions_of(key.scopes)

    def has_perm(self, permission, obj=None):
        return permission in self.permissions

    def has_perms(self, permissions, obj=None):
        return all(self.has_perm(permission) for permission in permissions)


def digest(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


def _new_secret(kind, tenant):
    return f"{kind}_{tenant.pk}_{secrets.token_urlsafe(32)}"


def _hospital_in(text, kind):
    found, _sep, rest = text.partition("_")
    number, _sep, secret = rest.partition("_")
    if found != kind or not (number.isascii() and number.isdigit()) or len(number) > 18 or not secret:
        raise NotKnown
    return _hospital(int(number))


def _hospital(pk):
    tenant = Tenant.objects.select_related("plan").filter(pk=pk, is_active=True).first()
    if tenant is None:
        raise NotKnown
    return tenant


# ------------------------------------------------------------------------- keys


def make_key(*, tenant, name, scopes, actor, expires_on=None):
    """(the row, the key itself). The key is never seen again after this."""
    allowed = scopes_for(actor)
    if not scopes or any(scope not in allowed for scope in scopes):
        raise ValidationError(_("Tick what it may do. You can only give what you may do yourself."))
    secret = _new_secret(KEY, tenant)
    with tenant_context(tenant):
        key = ApiKey.objects.create(
            tenant=tenant,
            name=name,
            scopes=[scope for scope in allowed if scope in scopes],
            expires_on=expires_on,
            created_by=actor,
            digest=digest(secret),
            hint=secret[-4:],
        )
    return key, secret


def switch_off(key, *, actor):
    ApiKey.objects.filter(pk=key.pk, revoked_at=None).update(
        revoked_at=timezone.now(), revoked_by=actor, updated_at=timezone.now()
    )


def holder_of(secret, address=""):
    """The `KeyHolder` behind a key, or `NotKnown`."""
    tenant = _hospital_in(secret, KEY)
    with tenant_context(tenant):
        key = ApiKey.objects.live().filter(digest=digest(secret)).first()
        if key is None:
            raise NotKnown
        key.tenant = tenant
        _note(ApiKey, key, last_used_from=address)
    return KeyHolder(key)


def _note(model, row, **more):
    now = timezone.now()
    if row.last_used_at is None or now - row.last_used_at > NOTE_EVERY:
        model.objects.filter(pk=row.pk).update(last_used_at=now, **more)


# ----------------------------------------------------------------- people's tokens


def _signing_key():
    """Its own key, so that nothing else signed with SECRET_KEY can be passed off as a token."""
    return hmac.new(settings.SECRET_KEY.encode(), b"hms.api.access-token", hashlib.sha256).digest()


def _access(session):
    now = timezone.now()
    claims = {
        "iss": ISSUER,
        "sub": str(session.user_id),
        "tenant": session.tenant_id,
        "sid": session.pk,
        "iat": now,
        "exp": now + settings.API_ACCESS_LIFETIME,
    }
    return jwt.encode(claims, _signing_key(), algorithm="HS256")


def _pair(session, refresh):
    return {
        "access": _access(session),
        "expires_in": int(settings.API_ACCESS_LIFETIME.total_seconds()),
        "refresh": refresh,
    }


def sign_in(user, *, device="", address=""):
    """A fresh pair of tokens for somebody whose password has just been checked."""
    tenant = user.tenant
    refresh = _new_secret(REFRESH, tenant)
    with tenant_context(tenant):
        session = ApiSession.objects.create(
            tenant=tenant,
            user=user,
            device=device[:200],
            address=address[:45],
            digest=digest(refresh),
            auth_hash=user.get_session_auth_hash(),
            expires_at=timezone.now() + settings.API_REFRESH_LIFETIME,
        )
    return _pair(session, refresh)


def _is_good(session, tenant):
    user = session.user
    return (
        session.revoked_at is None
        and session.expires_at > timezone.now()
        and user.is_active
        and user.tenant_id == tenant.pk
        and hmac.compare_digest(session.auth_hash, user.get_session_auth_hash())
    )


def user_of(token, address=""):
    """The member of staff behind an access token, with their session as `api_session`."""
    try:
        claims = jwt.decode(
            token,
            _signing_key(),
            algorithms=["HS256"],
            issuer=ISSUER,
            options={"require": ["exp", "iat", "iss", "sub", "tenant", "sid"]},
        )
        tenant = _hospital(int(claims["tenant"]))
        session_pk, user_pk = int(claims["sid"]), int(claims["sub"])
    except (jwt.InvalidTokenError, TypeError, ValueError) as exc:
        raise NotKnown from exc
    with tenant_context(tenant):
        session = ApiSession.objects.select_related("user").filter(pk=session_pk, user=user_pk).first()
        if session is None or not _is_good(session, tenant):
            raise NotKnown
        _note(ApiSession, session)
    user = session.user
    user.tenant, user.api_session = tenant, session
    return user


@transaction.atomic
def refresh(token):
    """A new pair for an old refresh token, which is used up by this."""
    tenant = _hospital_in(token, REFRESH)
    seen = digest(token)
    with tenant_context(tenant):
        rows = ApiSession.objects.select_for_update(of=("self",))
        session = rows.filter(digest=seen).first()
        if session is None:
            # Used before. Either the app lost our answer or somebody copied the token.
            # End it: the owner signs in again, the copy is worth nothing.
            rows.filter(last_digest=seen, revoked_at=None).update(revoked_at=timezone.now())
            return None
        session.user = get_user_model().objects.get(pk=session.user_id)
        if not _is_good(session, tenant):
            return None
        fresh = _new_secret(REFRESH, tenant)
        session.last_digest, session.digest = session.digest, digest(fresh)
        session.last_used_at = timezone.now()
        session.expires_at = timezone.now() + settings.API_REFRESH_LIFETIME
        session.save(update_fields=["last_digest", "digest", "last_used_at", "expires_at", "updated_at"])
        return _pair(session, fresh)


def sign_out(session):
    ApiSession.objects.filter(pk=session.pk, revoked_at=None).update(revoked_at=timezone.now())


def tidy(tenant):
    """Drop what was over a month ago. A list of apps signed in is for the ones that still are."""
    with tenant_context(tenant):
        old = timezone.now() - timedelta(days=30)
        ApiSession.objects.filter(Q(expires_at__lt=old) | Q(revoked_at__lt=old)).delete()
