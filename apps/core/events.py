"""Saying that something happened, without knowing who cares.

The laboratory releases a report; whether anybody is texted about it is not its business, and
it must never fail to release one because a message could not be written. So the laboratory
calls `announce`, and `apps.notifications` listens.
"""

import logging

from django.conf import settings
from django.db import transaction

log = logging.getLogger(__name__)

_listeners = []


def listen(listener):
    """Register a listener. Used as a decorator on `f(event, thing, **about)`."""
    if listener not in _listeners:
        _listeners.append(listener)
    return listener


def announce(event, thing, **about):
    """Tell whoever is listening. A listener that breaks is logged and changes nothing."""
    for listener in _listeners:
        try:
            # Its own savepoint: a database error inside must not poison the work that is
            # being announced.
            with transaction.atomic():
                listener(event, thing, **about)
        except Exception:
            if settings.EVENTS_RAISE:
                raise
            log.exception("Could not pass on %s for %s", event, type(thing).__name__)
