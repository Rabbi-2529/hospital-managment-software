from django.apps import AppConfig


class IpdConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.ipd"
    verbose_name = "Inpatients"

    def ready(self):
        from . import masters_specs, search, timeline_sources  # noqa: F401
