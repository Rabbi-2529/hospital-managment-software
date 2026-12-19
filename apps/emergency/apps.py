from django.apps import AppConfig


class EmergencyConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.emergency"
    verbose_name = "Emergency"

    def ready(self):
        from . import masters_specs, search, timeline_sources  # noqa: F401
