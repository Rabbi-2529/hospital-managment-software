"""Who changed what, from what to what, from where; and who opened which patient's record.

Not tenant-owned, like sign-in activity: the platform's own changes (a plan, a hospital) belong
to no hospital. Listed in `TENANCY_EXEMPT_MODELS`; hospital-facing views go through `for_tenant`.
Rows are only ever added: nothing here edits or deletes one.
"""

from django.db import models
from django.urls import reverse
from django.utils.translation import gettext_lazy as _


class Action(models.TextChoices):
    CREATE = "create", _("Added")
    UPDATE = "update", _("Changed")
    DELETE = "delete", _("Deleted")
    VIEW = "view", _("Opened")
    EXPORT = "export", _("Downloaded")
    RESTORE = "restore", _("Restored")


class AuditEntry(models.Model):
    tenant = models.ForeignKey(
        "tenants.Tenant", on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )
    at = models.DateTimeField(_("when"), auto_now_add=True, db_index=True)
    user = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: Kept as written, so the trail still names somebody whose account is gone.
    who = models.CharField(_("who"), max_length=200, blank=True)
    ip_address = models.GenericIPAddressField(_("IP address"), null=True, blank=True)
    path = models.CharField(_("page"), max_length=300, blank=True)
    action = models.CharField(_("what happened"), max_length=10, choices=Action.choices)
    #: "app_label.modelname"
    model = models.CharField(_("kind"), max_length=100)
    object_id = models.CharField(max_length=64, blank=True)
    object_repr = models.CharField(_("what"), max_length=200, blank=True)
    #: Changed: {field: [before, after]}. Added: {field: value}. Deleted: the whole row, to restore.
    changes = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-at", "-pk"]
        verbose_name = _("audit entry")
        verbose_name_plural = _("audit trail")
        indexes = [
            models.Index(fields=["tenant", "-at"], name="audit_tenant_at"),
            models.Index(fields=["model", "object_id"], name="audit_object"),
        ]
        permissions = [("restore_auditentry", "Can restore what was deleted")]

    def __str__(self):
        return f"{self.get_action_display()} {self.object_repr}"

    def get_absolute_url(self):
        return reverse("audit:entry", args=[self.pk])

    @classmethod
    def for_tenant(cls, tenant):
        return cls.objects.filter(tenant=tenant)

    @property
    def kind_label(self):
        from django.apps import apps

        try:
            return apps.get_model(self.model)._meta.verbose_name
        except LookupError:
            return self.model
