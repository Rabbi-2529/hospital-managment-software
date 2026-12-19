"""Counting how often something was tried.

Kept in the cache, so behind several servers it needs a shared one (Redis) to count across all
of them. With a cache for each process it still slows a guesser down, only less.
"""

from django.conf import settings
from django.core.cache import cache


def count(key, seconds):
    """How often `key` has been used in this stretch of `seconds`, this time included."""
    name = f"throttle:{key}"
    if cache.add(name, 1, seconds):
        return 1
    try:
        return cache.incr(name)
    except ValueError:  # it ran out between the two lines
        cache.set(name, 1, seconds)
        return 1


def allow(key, *, times, seconds):
    """True while `key` has been used no more than `times` in this stretch of `seconds`."""
    return count(key, seconds) <= times


def tries(key):
    """How often `key` has been counted in its stretch, without counting this look."""
    return cache.get(f"throttle:{key}") or 0


def forget(key):
    cache.delete(f"throttle:{key}")


def address_of(request):
    """Who is asking.

    `X-Forwarded-For` is written by whoever sent the request, except for what our own proxies
    add at the end of it. So it is read from the end, and only as far as there are proxies.
    """
    passed = [
        part.strip() for part in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if part.strip()
    ]
    ours = getattr(settings, "TRUSTED_PROXIES", 0)
    if ours and len(passed) >= ours:
        return passed[-ours]
    return request.META.get("REMOTE_ADDR") or "unknown"
