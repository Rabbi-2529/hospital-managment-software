from django.apps import AppConfig


class TheatreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.theatre"
    verbose_name = "Operation theatre"

    def ready(self):
        from . import masters_specs, search, timeline_sources  # noqa: F401
