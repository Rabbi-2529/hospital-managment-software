"""Stores and suppliers, in the shared master-data screens."""

from apps.masters.registry import MasterSpec, col, register, yes_no

register(
    MasterSpec(
        slug="stores",
        model_label="pharmacy.Store",
        title="Store",
        plural="Stores",
        group="Pharmacy",
        hint="Each place stock is kept. Untick the counter for one that only supplies the others.",
        columns=[
            col("name", "Name"),
            col("code", "Code"),
            col("branch", field="branch__name", title="Branch"),
            col("sells", "Has a counter", searchable=False, render=yes_no("sells")),
            col("is_active", "Active", searchable=False, render=yes_no("is_active")),
        ],
        form_fields=["branch", "name", "code", "sells", "is_active"],
        import_fields=["branch", "name", "code"],
        import_lookups={"branch": ("masters.Branch", "name")},
        select_related=("branch",),
    )
)
register(
    MasterSpec(
        slug="suppliers",
        model_label="pharmacy.Supplier",
        title="Supplier",
        plural="Suppliers",
        group="Pharmacy",
        hint="Who medicines are bought from, and how long they give to pay.",
        columns=[
            col("name", "Name"),
            col("contact_name", "Contact"),
            col("phone", "Phone"),
            col("credit_days", "Days to pay", searchable=False),
            col("is_active", "Active", searchable=False, render=yes_no("is_active")),
        ],
        form_fields=["name", "contact_name", "phone", "email", "address", "credit_days", "is_active"],
        import_fields=["name", "contact_name", "phone", "email", "address", "credit_days"],
    )
)
