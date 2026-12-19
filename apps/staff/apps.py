from django.apps import AppConfig


class StaffConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.staff"
    verbose_name = "Doctors & staff"

    def ready(self):
        from . import masters_specs, search, select2  # noqa: F401
