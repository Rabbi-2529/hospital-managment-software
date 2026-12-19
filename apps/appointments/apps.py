from django.apps import AppConfig


class AppointmentsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.appointments"
    verbose_name = "Appointments & OPD queue"

    def ready(self):
        from . import search, select2, timeline_sources  # noqa: F401
