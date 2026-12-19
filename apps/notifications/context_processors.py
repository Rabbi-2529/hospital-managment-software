from django.utils.functional import SimpleLazyObject

from .models import Notice

SHOWN = 8


def bell(request):
    """`bell` in the topbar. Asked for only where a page draws one."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or getattr(request, "tenant", None) is None:
        return {}

    def look():
        unread = Notice.objects.unread().filter(user=user)
        return {"count": unread.count(), "rows": list(unread[:SHOWN])}

    return {"bell": SimpleLazyObject(look)}
