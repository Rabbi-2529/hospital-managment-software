from django.apps import AppConfig


class RadiologyConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.radiology"
    verbose_name = "Radiology"

    def ready(self):
        from . import masters_specs, search, select2, timeline_sources  # noqa: F401
