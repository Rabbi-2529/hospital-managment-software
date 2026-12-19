from django.apps import AppConfig


class PharmacyConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.pharmacy"
    verbose_name = "Pharmacy"

    def ready(self):
        from . import masters_specs, search, timeline_sources  # noqa: F401
