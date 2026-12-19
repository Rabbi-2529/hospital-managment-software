"""What a webhook can be told about.

A message says that something happened and where to read it, never what it says. Whoever has
the address is not thereby somebody who may see the patient: reading it takes a key.
"""

from dataclasses import dataclass

from django.utils.translation import gettext_lazy as _


@dataclass(frozen=True)
class Event:
    label: object
    heard_as: str  # what `apps.core.events` calls it
    route: str  # the API's list of that kind of thing


EVENTS = {
    "patient.registered": Event(_("A patient was registered"), "patient_registered", "patients"),
    "appointment.booked": Event(_("An appointment was booked"), "appointment_booked", "appointments"),
    "appointment.moved": Event(_("An appointment was moved"), "appointment_moved", "appointments"),
    "appointment.cancelled": Event(
        _("An appointment was cancelled"), "appointment_cancelled", "appointments"
    ),
    "lab_report.released": Event(_("A laboratory report was released"), "lab_released", "lab-orders"),
    "admission.started": Event(_("A patient was admitted"), "admitted", "admissions"),
    "admission.ended": Event(_("A patient went home"), "discharged", "admissions"),
    "bill.issued": Event(_("A bill was issued"), "bill_issued", "bills"),
    "payment.received": Event(_("A payment was taken"), "payment_taken", "receipts"),
}

HEARD = {event.heard_as: name for name, event in EVENTS.items()}
