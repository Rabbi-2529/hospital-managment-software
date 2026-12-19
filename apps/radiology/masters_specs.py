"""The imaging lists, put into the shared master-data screens.

Phase 6 built one set of list, form and import screens; these four lines of data are
what it costs to have a fifth module use them.
"""

from apps.masters.registry import MasterSpec, col, register, yes_no

GROUP = "Imaging"


def register_specs():
    register(
        MasterSpec(
            slug="modalities",
            model_label="radiology.Modality",
            title="Modality",
            plural="Modalities",
            group=GROUP,
            hint="X-ray, ultrasound, CT. Tick radiation and the technician is asked about pregnancy.",
            columns=[
                col("name", "Name"),
                col("code", "Code"),
                col("uses_radiation", "Radiation", searchable=False, render=yes_no("uses_radiation")),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=["name", "code", "uses_radiation", "position", "is_active"],
            import_fields=["name", "code"],
            order=("position", "name"),
        )
    )
    register(
        MasterSpec(
            slug="imaging-machines",
            model_label="radiology.Machine",
            title="Imaging machine",
            plural="Imaging machines",
            group=GROUP,
            hint="Each machine or room that can be booked. Two patients cannot share one.",
            columns=[
                col("name", "Name"),
                col("modality", field="modality__name", title="Modality"),
                col("branch", field="branch__name", title="Branch"),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=["branch", "modality", "name", "is_active"],
            import_fields=["branch", "modality", "name"],
            import_lookups={
                "branch": ("masters.Branch", "name"),
                "modality": ("radiology.Modality", "code"),
            },
            select_related=("modality", "branch"),
            requires=("modalities",),
        )
    )
    register(
        MasterSpec(
            slug="imaging-procedures",
            model_label="radiology.ImagingProcedure",
            title="Imaging procedure",
            plural="Imaging procedures",
            group=GROUP,
            hint="What a doctor can ask for. Link a service to give it a price.",
            columns=[
                col("name", "Name"),
                col("code", "Code"),
                col("modality", field="modality__name", title="Modality"),
                col("body_part", "Body part"),
                col("service", field="service__name", title="Billed as"),
                col("duration_minutes", "Minutes"),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=[
                "modality",
                "name",
                "code",
                "body_part",
                "service",
                "uses_contrast",
                "preparation",
                "duration_minutes",
                "turnaround_hours",
                "is_active",
            ],
            import_fields=["modality", "name", "code", "body_part", "service"],
            import_lookups={
                "modality": ("radiology.Modality", "code"),
                "service": ("masters.Service", "code"),
            },
            select_related=("modality", "service"),
            requires=("modalities",),
        )
    )
    register(
        MasterSpec(
            slug="report-templates",
            model_label="radiology.ReportTemplate",
            title="Report template",
            plural="Report templates",
            group=GROUP,
            hint="Ready-made wording a radiologist starts from.",
            columns=[
                col("name", "Name"),
                col("modality", field="modality__name", title="Modality"),
                col("procedure", field="procedure__name", title="For"),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=[
                "name",
                "modality",
                "procedure",
                "technique",
                "findings",
                "impression",
                "is_active",
            ],
            select_related=("modality", "procedure"),
            requires=("modalities",),
        )
    )


register_specs()
