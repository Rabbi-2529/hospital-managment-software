from django.apps import AppConfig


class MastersConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.masters"
    verbose_name = "Master data"

    def ready(self):
        from . import select2  # noqa: F401  -- registers the Select2 sources
