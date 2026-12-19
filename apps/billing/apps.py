from django.apps import AppConfig


class BillingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.billing"
    verbose_name = "Patient billing"

    def ready(self):
        from . import masters_specs, search, timeline_sources  # noqa: F401
