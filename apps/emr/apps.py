from django.apps import AppConfig


class EmrConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.emr"
    verbose_name = "Consultation & EMR"

    def ready(self):
        from . import search, select2, timeline_sources  # noqa: F401
