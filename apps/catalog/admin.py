from django.contrib import admin

from .models import CatalogMedicine


@admin.register(CatalogMedicine)
class CatalogMedicineAdmin(admin.ModelAdmin):
    list_display = (
        "brand_name",
        "strength",
        "form_as_registered",
        "manufacturer",
        "unit_price",
        "dar_number",
    )
    list_filter = ("dose_form", "is_active")
    search_fields = ("search_text",)
