"""The lists the store and the asset register are built on."""

from apps.masters.registry import MasterSpec, col, register, yes_no

ACTIVE = col("is_active", "Active", searchable=False, render=yes_no("is_active"))

register(
    MasterSpec(
        slug="storerooms",
        model_label="inventory.Storeroom",
        title="Storeroom",
        plural="Storerooms",
        group="Inventory",
        hint="Where gloves, linen and paper are kept. Medicines have their own stores.",
        columns=[
            col("name", "Name"),
            col("code", "Code"),
            col("branch", "Branch", field="branch__name"),
            ACTIVE,
        ],
        form_fields=["branch", "name", "code", "is_active"],
        select_related=("branch",),
    )
)
register(
    MasterSpec(
        slug="item-categories",
        model_label="inventory.ItemCategory",
        title="Item category",
        plural="Item categories",
        group="Inventory",
        hint="Groups items, and lets a count be done one part of the store at a time.",
        columns=[col("name", "Name"), col("code", "Code"), ACTIVE],
        form_fields=["name", "code", "is_active"],
        import_fields=["name", "code"],
    )
)
register(
    MasterSpec(
        slug="items",
        model_label="inventory.Item",
        title="Item",
        plural="Items",
        group="Inventory",
        hint="Everything the store keeps that is not a medicine. Count in the unit it is handed out in.",
        columns=[
            col("name", "Name"),
            col("code", "Code"),
            col("category", "Category", field="category__name"),
            col("unit", "Unit", field="unit__name"),
            col("barcode", "Barcode"),
            ACTIVE,
        ],
        form_fields=["category", "name", "code", "unit", "barcode", "note", "is_active"],
        import_fields=["category", "name", "code", "unit", "barcode"],
        import_lookups={"category": ("inventory.ItemCategory", "code"), "unit": ("masters.Unit", "symbol")},
        select_related=("category", "unit"),
        requires=("item-categories",),
    )
)
register(
    MasterSpec(
        slug="asset-categories",
        model_label="inventory.AssetCategory",
        title="Asset category",
        plural="Asset categories",
        group="Inventory",
        hint="How long things of this kind last, and how often they need a service.",
        columns=[
            col("name", "Name"),
            col("code", "Code"),
            col("life_years", "Years", searchable=False),
            col("service_every_months", "Service every (months)", searchable=False),
            ACTIVE,
        ],
        form_fields=["name", "code", "method", "life_years", "rate", "service_every_months", "is_active"],
        import_fields=["name", "code", "life_years"],
    )
)
