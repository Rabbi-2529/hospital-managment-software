"""The bell."""

from django.contrib.auth import get_user_model

from apps.core.tenancy import require_current_tenant

from .models import Notice


def holders(permission):
    """Everybody here whose roles give them this."""
    app_label, codename = permission.split(".")
    return (
        get_user_model()
        .objects.filter(
            tenant=require_current_tenant(),
            is_active=True,
            roles__permissions__codename=codename,
            roles__permissions__content_type__app_label=app_label,
        )
        .distinct()
    )


def tell(users, text, *, url="", key="", urgent=False, but=None):
    """One line for each of them. While it is unread, saying it again only brings it up to date."""
    tenant, made = require_current_tenant(), 0
    for user in {user.pk: user for user in users if user is not None and user.is_active}.values():
        if but is not None and user.pk == but.pk:
            continue
        line = {"text": str(text)[:200], "url": url, "is_urgent": urgent}
        if key and Notice.objects.unread().filter(user=user, key=key).update(**line):
            continue
        Notice.objects.create(tenant=tenant, user=user, key=key, **line)
        made += 1
    return made
