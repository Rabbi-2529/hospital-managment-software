"""The components the bank makes, and what one bag of each costs."""

from apps.masters.registry import MasterSpec, col, register, yes_no

register(
    MasterSpec(
        slug="blood-components",
        model_label="bloodbank.BloodComponent",
        title="Blood component",
        plural="Blood components",
        group="Blood bank",
        hint="What a bag can be separated into, how long each keeps and what it costs.",
        columns=[
            col("name", "Name"),
            col("code", "Code"),
            col("shelf_days", "Keeps (days)", searchable=False),
            col("storage", "Kept at"),
            col("charge", "Charge", searchable=False),
            col("is_active", "Active", searchable=False, render=yes_no("is_active")),
        ],
        form_fields=["name", "code", "kind", "shelf_days", "storage", "charge", "is_active"],
    )
)
