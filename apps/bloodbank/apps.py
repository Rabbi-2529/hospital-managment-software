from django.apps import AppConfig


class BloodbankConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.bloodbank"
    verbose_name = "Blood bank"

    def ready(self):
        from . import masters_specs, search, timeline_sources  # noqa: F401
