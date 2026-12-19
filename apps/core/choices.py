"""Choice sets shared by more than one app, kept here to avoid cross-app imports."""

from django.db import models
from django.utils.translation import gettext_lazy as _


class ThemeMode(models.TextChoices):
    LIGHT = "light", _("Light")
    DARK = "dark", _("Dark")
    SYSTEM = "system", _("Follow the device")


class Density(models.TextChoices):
    COMFORTABLE = "comfortable", _("Comfortable")
    COMPACT = "compact", _("Compact")


class ShadowStrength(models.TextChoices):
    NONE = "none", _("Flat")
    SOFT = "soft", _("Soft")
    MEDIUM = "medium", _("Medium")
    STRONG = "strong", _("Strong")


class Gender(models.TextChoices):
    MALE = "male", _("Male")
    FEMALE = "female", _("Female")
    OTHER = "other", _("Other")
