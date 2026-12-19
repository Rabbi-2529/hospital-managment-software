from django.apps import AppConfig


class InventoryConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.inventory"
    verbose_name = "Inventory and assets"

    def ready(self):
        from . import masters_specs, search  # noqa: F401
