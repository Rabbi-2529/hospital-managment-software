"""The impersonation banner, and platform announcements for hospital staff."""


def impersonation(request):
    tenant = getattr(request, "impersonated_tenant", None)
    context = {"impersonating": tenant}

    announcements = []
    maintenance = None
    current = getattr(request, "tenant", None)
    user = getattr(request, "user", None)
    if current is not None and user is not None and user.is_authenticated:
        from .models import Announcement

        for item in Announcement.live_for(current)[:5]:
            if item.is_maintenance and maintenance is None:
                maintenance = item
            else:
                announcements.append(item)

    context["announcements"] = announcements
    context["maintenance_notice"] = maintenance
    return context
