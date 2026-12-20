"""Is this copy licensed, and what does its licence allow?

Read by `Hospital.is_read_only` and `Hospital.can()`/`includes()`, so a missing or lapsed
licence reaches every place the subscription already reaches (the pages, the API, the
patient portal) through the same doors:

* **active** -- everything the key allows.
* **ending** -- the same, with a notice in the last 30 days.
* **grace** -- past the expiry date but inside LICENCE_GRACE_DAYS: everything still works,
  with a warning, so a renewal that is a few days late stops nobody.
* **expired**, **missing**, **invalid** -- read-only. Staff can open and print every
  record; nothing new is recorded until a key is installed. A patient's record is never
  locked away over a licence.

With LICENCE_REQUIRED off (development, tests, and the vendor's own hosting if it chooses)
none of this applies.
"""

import time
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop as N_

from .keys import BadKey, Licence, read

CACHE_KEY = "licensing:status:v1"
#: A page asks about every module for its menu: this process keeps the answer a few seconds.
MEMO_SECONDS = 5
_memo = {}
ENDING_DAYS = 30

OFF, ACTIVE, ENDING, GRACE, EXPIRED, MISSING, INVALID = (
    "off",
    "active",
    "ending",
    "grace",
    "expired",
    "missing",
    "invalid",
)
WORKING = {OFF, ACTIVE, ENDING, GRACE}


class LicenceLimit(ValueError):
    """Adding this would take the installation past what its licence covers."""


@dataclass(frozen=True)
class Status:
    state: str
    licence: Licence | None = None
    problem: str = ""
    source: str = ""  # "setting" (LICENCE_KEY) or "installed"

    @property
    def label(self):
        return {
            OFF: _("Not required"),
            ACTIVE: _("Active"),
            ENDING: _("Ending soon"),
            GRACE: _("Expired, still working"),
            EXPIRED: _("Expired"),
            MISSING: _("No licence"),
            INVALID: _("Not valid"),
        }[self.state]

    @property
    def working(self):
        return self.state in WORKING

    @property
    def days_left(self):
        if self.licence is None:
            return None
        return (self.licence.expires - timezone.localdate()).days

    @property
    def grace_ends(self):
        return self.licence.expires + timedelta(days=grace_days()) if self.licence else None


def required():
    return bool(getattr(settings, "LICENCE_REQUIRED", False))


def grace_days():
    return int(getattr(settings, "LICENCE_GRACE_DAYS", 14))


def _key_in_force():
    """(key text, where it came from): the LICENCE_KEY setting wins over an installed key."""
    configured = (getattr(settings, "LICENCE_KEY", "") or "").strip()
    if configured:
        return configured, "setting"
    from .models import InstalledLicence

    latest = InstalledLicence.objects.order_by("-installed_at", "-id").values_list("key", flat=True).first()
    return (latest, "installed") if latest else ("", "")


def evaluate(text, source="", today=None):
    """The Status a key gives on a day. Pure, apart from reading the vendor keys."""
    if not text:
        return Status(MISSING, problem=_("No licence key has been installed."))
    try:
        licence = read(text)
    except BadKey as exc:
        return Status(INVALID, problem=_(str(exc)), source=source)
    today = today or timezone.localdate()
    if today > licence.expires + timedelta(days=grace_days()):
        state = EXPIRED
    elif today > licence.expires:
        state = GRACE
    elif (licence.expires - today).days < ENDING_DAYS:
        state = ENDING
    else:
        state = ACTIVE
    return Status(state, licence=licence, source=source)


def status():
    """This copy's licence status, cached briefly: it is read on every request.

    Held for MEMO_SECONDS in this process and a minute in the shared cache, so a key
    installed through one server process reaches the others within the minute.
    """
    if not required():
        return Status(OFF)
    held = _memo.get("status")
    if held and held[1] > time.monotonic():
        return held[0]
    found = cache.get(CACHE_KEY)
    if found is None:
        found = evaluate(*_key_in_force())
        cache.set(CACHE_KEY, found, 60)
    _memo["status"] = (found, time.monotonic() + MEMO_SECONDS)
    return found


def forget():
    """After a key is installed: read it again on the next request, not in a minute."""
    _memo.clear()
    cache.delete(CACHE_KEY)


def allows_writing():
    return status().working


def allows_module(key):
    """A module outside the licence is gone for every hospital on the copy."""
    current = status()
    return current.licence is None or current.licence.allows_module(key)


# ----------------------------------------------------------------------------- limits
def counts():
    """What the installation holds now, for each limit a key can set."""
    from django.contrib.auth import get_user_model

    from apps.masters.models import Branch
    from apps.tenants.models import Tenant

    return {
        "hospitals": Tenant._base_manager.count(),
        "branches": Branch._base_manager.filter(is_deleted=False).count(),
        "users": get_user_model()._base_manager.filter(is_platform_staff=False, is_active=True).count(),
    }


LIMIT_WORDS = {
    "hospitals": N_(
        "This copy is licensed for %(limit)s hospitals and already has %(used)s. "
        "A licence for more is needed to add another."
    ),
    "branches": N_(
        "This copy is licensed for %(limit)s branches and already has %(used)s. "
        "A licence for more is needed to add another."
    ),
    "users": N_(
        "This copy is licensed for %(limit)s staff accounts and already has %(used)s in use. "
        "Turn off an account nobody uses, or get a licence for more."
    ),
}


def check_room(name, adding=1):
    """Raise LicenceLimit if adding `adding` more `name` would pass the licence."""
    current = status()
    if current.state == OFF:
        return
    if not current.working:
        raise LicenceLimit(_("This copy has no licence in force, so nothing new can be added."))
    limit = current.licence.limit(name)
    if not limit:
        return
    used = counts()[name]
    if used + adding > limit:
        raise LicenceLimit(_(LIMIT_WORDS[name]) % {"limit": limit, "used": used})


def validate_room(name, field=None):
    """check_room for a model's clean(): the same refusal as a form error."""
    try:
        check_room(name)
    except LicenceLimit as exc:
        raise ValidationError({field: str(exc)} if field else str(exc)) from exc
