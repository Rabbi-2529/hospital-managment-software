"""Specialities, offered through the Phase 6 master-data registry.

A speciality is master data like any other -- a short list somebody maintains once --
so it gets its list, form, bulk import and export from the registry rather than from a
second set of views written here. This file is also the proof that the registry is
genuinely extensible by another app, which was the point of building it.
"""

from apps.masters.registry import MasterSpec, col, register, yes_no


def register_specs():
    register(
        MasterSpec(
            slug="specialities",
            model_label="staff.Speciality",
            title="Speciality",
            plural="Specialities",
            group="Organisation",
            columns=[
                col("name", "Name"),
                col("code", "Code"),
                col("description", "Description"),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=["name", "code", "description", "is_active"],
            import_fields=["name", "code", "description"],
            hint="Cardiology, paediatrics, and the rest. Doctors can hold more than one.",
        )
    )


register_specs()
