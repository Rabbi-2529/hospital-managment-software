from django.apps import AppConfig


class HrmConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.hrm"
    verbose_name = "HR and payroll"

    def ready(self):
        from . import masters_specs, search  # noqa: F401
