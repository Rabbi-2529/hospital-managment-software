from django.apps import AppConfig


class LabConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.lab"
    verbose_name = "Laboratory"

    def ready(self):
        from . import search, select2, timeline_sources  # noqa: F401
