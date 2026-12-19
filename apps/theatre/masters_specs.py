"""Theatres, the operation list and the safety checklist, in the shared list screens."""

from apps.masters.registry import MasterSpec, col, register, yes_no

register(
    MasterSpec(
        slug="theatres",
        model_label="theatre.Theatre",
        title="Theatre",
        plural="Theatres",
        group="Operation theatre",
        hint="Each room operations happen in, and how long it takes to clean.",
        columns=[
            col("name", "Name"),
            col("branch", field="branch__name", title="Branch"),
            col("turnover_minutes", "Cleaning (min)", searchable=False),
            col("is_active", "Active", searchable=False, render=yes_no("is_active")),
        ],
        form_fields=["branch", "name", "turnover_minutes", "is_active"],
        import_fields=["branch", "name", "turnover_minutes"],
        import_lookups={"branch": ("masters.Branch", "name")},
        select_related=("branch",),
    )
)
register(
    MasterSpec(
        slug="procedures",
        model_label="theatre.Procedure",
        title="Operation",
        plural="Operations",
        group="Operation theatre",
        hint="What is done here, how long it takes and which price list entry is the package.",
        columns=[
            col("name", "Name"),
            col("department", field="department__name", title="Department"),
            col("minutes", "Minutes", searchable=False),
            col("service", field="service__name", title="Price list entry"),
            col("includes_items", "Includes items", searchable=False, render=yes_no("includes_items")),
            col("is_active", "Active", searchable=False, render=yes_no("is_active")),
        ],
        form_fields=["name", "department", "minutes", "service", "includes_items", "has_side", "is_active"],
        import_fields=["name", "department", "minutes", "service"],
        import_lookups={
            "department": ("masters.Department", "name"),
            "service": ("masters.Service", "name"),
        },
        select_related=("department", "service"),
    )
)
register(
    MasterSpec(
        slug="theatre-checks",
        model_label="theatre.ChecklistItem",
        title="Safety check",
        plural="Safety checklist",
        group="Operation theatre",
        hint="What is asked at each pause. It starts as the WHO list.",
        columns=[
            col("stage", "When", searchable=False, render=lambda o, v: o.get_stage_display()),
            col("position", "Order", searchable=False),
            col("text", "Check"),
            col("is_active", "Active", searchable=False, render=yes_no("is_active")),
        ],
        form_fields=["stage", "text", "position", "is_active"],
        import_fields=["stage", "text", "position"],
    )
)
