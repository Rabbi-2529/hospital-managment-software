"""Who is signed in to the portal.

Kept under a key of its own, beside whatever else is in the session. Nothing here touches
`request.user`, which stays anonymous for a patient.
"""

import time

from .models import PortalAccount

KEY = "portal"
IDLE = 30 * 60


def sign_in(request, account):
    # A new session number, so one planted before signing in is worth nothing afterwards.
    request.session.cycle_key()
    request.session[KEY] = {
        "account": account.pk,
        "tenant": account.tenant_id,
        "hash": account.session_hash,
        "at": int(time.time()),
    }


def sign_out(request):
    request.session.pop(KEY, None)


def current(request, tenant):
    """The account signed in at this hospital, or None."""
    held = request.session.get(KEY)
    if not held or held.get("tenant") != tenant.pk:
        return None
    if time.time() - held.get("at", 0) > IDLE:
        sign_out(request)
        return None
    account = PortalAccount.objects.filter(pk=held.get("account"), is_active=True).first()
    if account is None or not account.owns(held.get("hash")):
        sign_out(request)
        return None
    if time.time() - held["at"] > 60:
        request.session[KEY] = {**held, "at": int(time.time())}
    return account


def choose(request, patient_id):
    request.session[KEY] = {**request.session[KEY], "patient": patient_id}


def chosen(request):
    return (request.session.get(KEY) or {}).get("patient")
