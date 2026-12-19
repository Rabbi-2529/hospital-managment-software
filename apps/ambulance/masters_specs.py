"""The vehicles and the people who drive them."""

from apps.masters.registry import MasterSpec, col, register, yes_no

ACTIVE = col("is_active", "Active", searchable=False, render=yes_no("is_active"))

register(
    MasterSpec(
        slug="ambulance-drivers",
        model_label="ambulance.Driver",
        title="Driver",
        plural="Drivers",
        group="Ambulance",
        hint="Who may drive, and when their licence runs out.",
        columns=[
            col("name", "Name"),
            col("phone", "Phone"),
            col("licence_no", "Licence"),
            col("licence_until", "Valid until", searchable=False),
            ACTIVE,
        ],
        form_fields=["name", "phone", "licence_no", "licence_until", "is_active"],
    )
)
register(
    MasterSpec(
        slug="ambulances",
        model_label="ambulance.Ambulance",
        title="Ambulance",
        plural="Ambulances",
        group="Ambulance",
        hint="Each vehicle, what it charges and when its papers run out.",
        columns=[
            col("name", "Call sign"),
            col("plate", "Number plate"),
            col("branch", "Branch", field="branch__name"),
            col("base_fee", "Going out", searchable=False),
            col("per_km", "Per km", searchable=False),
            ACTIVE,
        ],
        form_fields=[
            "branch",
            "name",
            "plate",
            "kind",
            "driver",
            "odometer",
            "base_fee",
            "included_km",
            "per_km",
            "waiting_per_hour",
            "fitness_until",
            "tax_until",
            "insurance_until",
            "is_active",
        ],
        select_related=("branch",),
    )
)
