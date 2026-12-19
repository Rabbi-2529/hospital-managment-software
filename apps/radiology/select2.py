"""Imaging pickers for the shared Select2 registry."""

from apps.core.select2 import register_select2

from .models import ImagingProcedure

register_select2(
    "imaging_procedure",
    model=ImagingProcedure,
    search_fields=["name", "code", "body_part", "modality__name"],
    label=lambda p: p.name,
    subtitle=lambda p: " / ".join(filter(None, [p.modality.name, p.preparation])),
    permission="radiology.view_imagingprocedure",
    min_length=1,
    order_by=("name",),
)
