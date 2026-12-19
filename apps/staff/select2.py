"""Doctor and speciality pickers, used by appointments and every later clinical phase."""

from apps.core.select2 import register_select2

from .models import Doctor, Speciality


def _doctor_label(doctor):
    return doctor.display_name


def _doctor_subtitle(doctor):
    bits = [doctor.speciality_names, doctor.department.name if doctor.department_id else ""]
    return " / ".join(b for b in bits if b)


register_select2(
    "doctor",
    model=Doctor,
    search_fields=["user__full_name", "code", "registration_no", "specialities__name"],
    label=_doctor_label,
    subtitle=_doctor_subtitle,
    permission="staff.view_doctor",
    order_by=("user__full_name",),
)

register_select2(
    "speciality",
    model=Speciality,
    search_fields=["name", "code"],
    label=lambda s: s.name,
    permission="staff.view_speciality",
    order_by=("name",),
)
