"""Patient picker, used by every later phase that needs "which patient?"."""

from django.db.models import Q

from apps.core.crypto import digest
from apps.core.select2 import register_select2

from .models import Patient


def _label(patient):
    return f"{patient.mrn} -- {patient.full_name}"


def _subtitle(patient):
    bits = [patient.get_gender_display(), patient.age_display]
    if patient.phone:
        bits.append(patient.phone)
    return " / ".join(b for b in bits if b and b != "--")


register_select2(
    "patient",
    model=Patient,
    search_fields=["mrn", "full_name", "phone", "alt_phone"],
    # The national ID is encrypted: found by its fingerprint, the whole number only.
    exact=lambda term: Q(nid_digest=digest(term)),
    label=_label,
    subtitle=_subtitle,
    permission="patients.view_patient",
    # Nobody should be able to page through every patient in the hospital from a
    # dropdown; make them know who they are looking for.
    min_length=2,
    order_by=("full_name",),
)
