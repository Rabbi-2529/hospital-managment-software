from django.apps import AppConfig


class AmbulanceConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.ambulance"
    verbose_name = "Ambulance service"

    def ready(self):
        from . import masters_specs, search, timeline_sources  # noqa: F401
