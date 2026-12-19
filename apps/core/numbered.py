"""Small pieces nearly every app's models need."""

from decimal import ROUND_HALF_UP, Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from .models import TenantOwnedModel, TenantQuerySet

ZERO = Decimal("0.00")
CENT = Decimal("0.01")


def money(value):
    return Decimal(value or 0).quantize(CENT, ROUND_HALF_UP)


def user_key(**kwargs):
    """Who did it. The row outlives their account."""
    return models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+", **kwargs
    )


def amount_field(label, **kwargs):
    kwargs.setdefault("validators", [MinValueValidator(ZERO)])
    kwargs.setdefault("default", 0)
    return models.DecimalField(label, max_digits=14, decimal_places=2, **kwargs)


class ActiveQuerySet(TenantQuerySet):
    def active(self):
        return self.filter(is_active=True)


class NumberedModel(TenantOwnedModel):
    number = models.CharField(_("number"), max_length=30, blank=True)

    class Meta:
        abstract = True

    def __str__(self):
        return self.number


def unique_number(name):
    return models.UniqueConstraint(
        fields=["tenant", "number"], condition=Q(number__gt=""), name=f"uniq_{name}_number_per_tenant"
    )
