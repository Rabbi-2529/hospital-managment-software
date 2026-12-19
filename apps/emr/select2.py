"""Pickers this phase adds to the shared Select2 registry."""

from apps.core.select2 import register_select2
from apps.masters.models import Diagnosis, Medicine


def _medicine_label(medicine):
    return medicine.full_label


def _medicine_subtitle(medicine):
    bits = [medicine.get_dose_form_display()]
    if medicine.manufacturer:
        bits.append(medicine.manufacturer)
    bits.extend(str(w) for w in medicine.warnings)
    return " / ".join(b for b in bits if b)


def _medicine_directions(medicine):
    """The usual directions, so picking a medicine fills the line in."""
    return {
        "dose": medicine.default_dose,
        "frequency": medicine.default_frequency,
        "duration": medicine.default_duration,
        "instructions": medicine.default_instructions,
    }


register_select2(
    "medicine",
    model=Medicine,
    search_fields=["brand_name", "generic_name", "code"],
    label=_medicine_label,
    subtitle=_medicine_subtitle,
    extra=_medicine_directions,
    permission="masters.view_medicine",
    min_length=2,
    order_by=("brand_name",),
)


def _diagnosis_label(diagnosis):
    return f"{diagnosis.code} -- {diagnosis.title}"


register_select2(
    "icd10",
    model=Diagnosis,
    search_fields=["code", "title"],
    label=_diagnosis_label,
    permission="masters.view_diagnosis",
    min_length=2,
    order_by=("code",),
    # ICD-10 is the same list for every hospital; see TENANCY_EXEMPT_MODELS.
    global_reference=True,
)
