"""Consent wording, in the shared master-data screens."""

from apps.masters.registry import MasterSpec, col, register, yes_no

register(
    MasterSpec(
        slug="consent-templates",
        model_label="ipd.ConsentTemplate",
        title="Consent template",
        plural="Consent templates",
        group="Inpatients",
        hint="Wording for consent forms. Each form copies it, so editing one changes nothing already signed.",
        columns=[
            col("name", "Name"),
            col("is_active", "Active", searchable=False, render=yes_no("is_active")),
        ],
        form_fields=["name", "body", "is_active"],
        import_fields=["name", "body"],
    )
)
