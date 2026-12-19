"""Abstract bases every app builds on."""

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .tenancy import TenantMissingError, get_current_tenant, is_tenant_bypassed


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class SoftDeleteMixin(models.Model):
    """Keeps clinical and financial records recoverable instead of destroying them.

    `delete()` marks the row; `delete(hard=True)` really removes it.
    """

    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        abstract = True

    def delete(self, using=None, keep_parents=False, hard=False):
        if hard:
            return super().delete(using=using, keep_parents=keep_parents)
        self.is_deleted = True
        self.deleted_at = timezone.now()
        self.save(update_fields=["is_deleted", "deleted_at", "updated_at"])
        return (1, {self._meta.label: 1})

    def restore(self):
        self.is_deleted = False
        self.deleted_at = None
        self.save(update_fields=["is_deleted", "deleted_at", "updated_at"])


class TenantQuerySet(models.QuerySet):
    def alive(self):
        """Rows not soft-deleted. Only for models using `SoftDeleteMixin`."""
        return self.filter(is_deleted=False)

    def visible(self):
        """`alive()` on a soft-deletable model, everything on any other.

        Exists because `alive()` is defined here, on every tenant queryset, while
        `is_deleted` exists only on the models that mix in `SoftDeleteMixin` -- so
        `hasattr(qs, "alive")` is always true and tells a caller nothing. Form code
        that narrowed its dropdowns that way crashed with a `FieldError` on every
        model without the column. Ask for `visible()` and the queryset decides.
        """
        if any(f.name == "is_deleted" for f in self.model._meta.local_fields):
            return self.alive()
        return self


class TenantManager(models.Manager.from_queryset(TenantQuerySet)):
    """Scopes every query to the current tenant. Fails closed: no tenant -> no rows."""

    def get_queryset(self):
        qs = super().get_queryset()
        if is_tenant_bypassed():
            return qs
        tenant = get_current_tenant()
        if tenant is None:
            return qs.none()
        return qs.filter(tenant=tenant)


class TenantOwnedModel(TimeStampedModel):
    """Base for all hospital data.

    `objects` is tenant-scoped and is what application code must use.
    `all_objects` is unscoped and belongs to `apps.platform` only.
    """

    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        related_name="+",
        editable=False,
        verbose_name=_("hospital"),
    )

    # Two managers on purpose: ruff cannot tell TenantManager is a manager, hence the noqa.
    objects = TenantManager()
    all_objects = models.Manager()  # noqa: DJ012

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self.tenant_id:
            tenant = get_current_tenant()
            if tenant is None:
                raise TenantMissingError(
                    f"Cannot save {type(self).__name__} without an active tenant. "
                    f"Wrap the call in apps.core.tenancy.tenant_context(tenant)."
                )
            self.tenant = tenant
        super().save(*args, **kwargs)
