"""Who pays besides the patient."""

from apps.masters.registry import MasterSpec, col, register, yes_no

register(
    MasterSpec(
        slug="payers",
        model_label="masters.Payer",
        title="Insurer or employer",
        plural="Insurers and employers",
        group="Catalogue & finance",
        hint="Anybody who pays for patients: insurers, the companies that administer for them, employers.",
        columns=[
            col("name", "Name"),
            col("code", "Code"),
            col("kind", "Kind", render=lambda o, v: o.get_kind_display()),
            col("phone", "Phone"),
            col("credit_days", "Days to pay", searchable=False),
            col("needs_preauth", "Agrees first", searchable=False, render=yes_no("needs_preauth")),
            col("is_active", "Active", searchable=False, render=yes_no("is_active")),
        ],
        form_fields=[
            "name",
            "code",
            "kind",
            "contact_name",
            "phone",
            "email",
            "address",
            "credit_days",
            "needs_preauth",
            "is_active",
        ],
        import_fields=["name", "code", "kind", "phone", "email"],
    )
)
