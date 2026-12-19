"""The medicine catalogue every hospital and shop on the installation picks from.

DGDA (the Directorate General of Drug Administration) registers about 41,000 brands. Typing
them in, one hospital at a time, is weeks of work that every hospital would repeat. So the
platform keeps one list, and a hospital *adopts* the entries it stocks: that copies them
into its own medicine list (`masters.Medicine`), where it may rename, price and flag them as
it likes. The catalogue itself is the platform's, not a hospital's: nothing in it is private.
"""

from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import TimeStampedModel
from apps.masters.models import DoseForm


class CatalogMedicine(TimeStampedModel):
    """One registered brand: what DGDA's register says about it."""

    brand_name = models.CharField(_("brand name"), max_length=150)
    # Wide enough for DGDA's longest combinations (twenty-odd vitamins in one tablet).
    generic_name = models.CharField(_("generic"), max_length=500, blank=True)
    strength = models.CharField(_("strength"), max_length=300, blank=True)
    dose_form = models.CharField(_("form"), max_length=20, choices=DoseForm.choices, default=DoseForm.OTHER)
    #: As DGDA writes it ("Powder For Suspension", "Xr Tablet"): more than our forms say.
    form_as_registered = models.CharField(_("form as registered"), max_length=60, blank=True)
    manufacturer = models.CharField(_("manufacturer"), max_length=150, blank=True)
    pack_size = models.CharField(_("pack size"), max_length=60, blank=True, help_text=_("e.g. 10 x 10"))
    unit_price = models.DecimalField(_("MRP of one"), max_digits=12, decimal_places=2, null=True, blank=True)
    dar_number = models.CharField(
        _("DAR no."),
        max_length=30,
        blank=True,
        db_index=True,
        help_text=_("DGDA's registration number (Drug Administration Registration)."),
    )
    is_active = models.BooleanField(_("active"), default=True)
    #: Brand, strength, generic, maker and DAR number in lower case, for a quick search.
    search_text = models.CharField(max_length=600, blank=True, editable=False, db_index=True)

    class Meta:
        ordering = ["brand_name", "strength"]
        verbose_name = _("catalogue medicine")
        verbose_name_plural = _("catalogue medicines")
        constraints = [
            models.UniqueConstraint(
                fields=["brand_name", "strength", "form_as_registered", "manufacturer"],
                name="uniq_catalog_medicine",
            ),
        ]

    def __str__(self):
        return " ".join(part for part in (self.brand_name, self.strength, self.form_as_registered) if part)

    def save(self, *args, **kwargs):
        self.search_text = search_text(
            self.brand_name, self.strength, self.generic_name, self.manufacturer, self.dar_number
        )
        super().save(*args, **kwargs)


def search_text(*parts):
    return " ".join(part for part in parts if part).lower()[:600]
