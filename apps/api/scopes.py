"""What a key can be allowed to do, in words an administrator can choose from.

Each is a bundle of the same permissions roles are made of, so an endpoint asks one question
whoever is calling. Nobody can put on a key what they may not do themselves.
"""

from dataclasses import dataclass

from django.utils.translation import gettext_lazy as _


@dataclass(frozen=True)
class Scope:
    label: object
    permissions: tuple


SCOPES = {
    "directory:read": Scope(
        _("See branches, departments, doctors and services"),
        ("masters.view_branch", "masters.view_department", "masters.view_service", "staff.view_doctor"),
    ),
    "patients:read": Scope(_("See patients' details"), ("patients.view_patient",)),
    "patients:write": Scope(
        _("Register patients and change their details"),
        ("patients.view_patient", "patients.add_patient", "patients.change_patient"),
    ),
    "appointments:read": Scope(
        _("See appointments and free times"), ("appointments.view_appointment", "staff.view_doctor")
    ),
    "appointments:write": Scope(
        _("Book, move and cancel appointments"),
        (
            "appointments.view_appointment",
            "appointments.add_appointment",
            "appointments.change_appointment",
            "staff.view_doctor",
        ),
    ),
    "records:read": Scope(
        _("Read medical records: allergies, signed notes, prescriptions, vital signs and stays"),
        (
            "patients.view_patientallergy",
            "patients.view_chroniccondition",
            "emr.view_consultation",
            "emr.view_prescription",
            "emr.view_vitals",
            "ipd.view_admission",
        ),
    ),
    "lab:read": Scope(
        _("Read laboratory orders, and results once released"), ("lab.view_laborder", "lab.view_labtest")
    ),
    "billing:read": Scope(_("See bills and receipts"), ("billing.view_bill", "billing.view_receipt")),
    "stock:read": Scope(
        _("See stock in the store and the pharmacy"),
        (
            "inventory.view_item",
            "inventory.view_itemlevel",
            "masters.view_medicine",
            "pharmacy.view_stocklevel",
        ),
    ),
}


def permissions_of(names):
    return {permission for name in names if name in SCOPES for permission in SCOPES[name].permissions}


def scopes_for(user):
    """The scopes this person could do all of themselves."""
    return [name for name, scope in SCOPES.items() if all(user.has_perm(p) for p in scope.permissions)]
