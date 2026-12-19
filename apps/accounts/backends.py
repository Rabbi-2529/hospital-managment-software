"""Permissions come from roles.

`ModelBackend` still handles authentication and the superuser shortcut; this backend only
contributes the permissions a user inherits from the roles their hospital gave them,
less those of modules the hospital's plan does not include.
"""

from django.contrib.auth.backends import BaseBackend
from django.contrib.auth.models import Permission

from apps.subscriptions.features import app_included


class RolePermissionBackend(BaseBackend):
    """Adds `Role.permissions` to whatever `ModelBackend` already grants."""

    def authenticate(self, request, **kwargs):
        return None  # authentication is ModelBackend's job

    def get_all_permissions(self, user_obj, obj=None):
        if obj is not None or not user_obj.is_active or user_obj.is_anonymous:
            return set()
        if not hasattr(user_obj, "_role_perm_cache"):
            codes = (
                Permission.objects.filter(roles__users=user_obj)
                .select_related("content_type")
                .values_list("content_type__app_label", "content_type__model", "codename")
                .distinct()
            )
            tenant = getattr(user_obj, "tenant", None)
            user_obj._role_perm_cache = {
                f"{app_label}.{codename}"
                for app_label, model, codename in codes
                if tenant is None or app_included(tenant, app_label, model)
            }
        return user_obj._role_perm_cache

    def has_perm(self, user_obj, perm, obj=None):
        return perm in self.get_all_permissions(user_obj, obj)
