from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _


class InstalledLicence(models.Model):
    """Every key put into this copy, newest first; the newest one is the one in force.

    Not tenant-owned: a licence covers the whole installation, every hospital on it.
    Kept rather than overwritten, so that "who changed the licence, and when" has an answer.
    """

    key = models.TextField(_("licence key"))
    licensee = models.CharField(_("licensed to"), max_length=200, blank=True)
    expires = models.DateField(_("expires"), null=True, blank=True)
    installed_at = models.DateTimeField(_("installed"), auto_now_add=True)
    installed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("installed by"),
    )

    class Meta:
        ordering = ["-installed_at", "-id"]
        verbose_name = _("installed licence")
        verbose_name_plural = _("installed licences")

    def __str__(self):
        return self.licensee or str(self.pk)
