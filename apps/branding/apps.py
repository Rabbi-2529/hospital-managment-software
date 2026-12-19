from django.apps import AppConfig


class BrandingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.branding"
    verbose_name = "Branding & appearance"

    def ready(self):
        from . import signals  # noqa: F401
