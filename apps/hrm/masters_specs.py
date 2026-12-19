"""Leave types and the lines a payslip is made of."""

from apps.masters.registry import MasterSpec, col, register, yes_no

ACTIVE = col("is_active", "Active", searchable=False, render=yes_no("is_active"))

register(
    MasterSpec(
        slug="leave-types",
        model_label="hrm.LeaveType",
        title="Leave type",
        plural="Leave types",
        group="Staff",
        hint="Casual, sick, earned: how many days a year, whether they are paid and what can be carried over.",
        columns=[
            col("name", "Name"),
            col("code", "Code"),
            col("days_per_year", "Days a year", searchable=False),
            col("is_paid", "Paid", searchable=False, render=yes_no("is_paid")),
            col("carry_up_to", "Carried over", searchable=False),
            ACTIVE,
        ],
        form_fields=[
            "name",
            "code",
            "days_per_year",
            "is_paid",
            "carry_up_to",
            "counts_days_off",
            "for_gender",
            "is_active",
        ],
    )
)
register(
    MasterSpec(
        slug="pay-items",
        model_label="hrm.PayItem",
        title="Pay item",
        plural="Pay items",
        group="Staff",
        hint="The lines on a payslip: house rent, medical allowance, provident fund, tax.",
        columns=[
            col("name", "Name"),
            col("code", "Code"),
            col("kind", "Kind", render=lambda item, _view: item.get_kind_display()),
            ACTIVE,
        ],
        form_fields=["name", "code", "kind", "is_active"],
    )
)
