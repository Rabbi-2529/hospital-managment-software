"""What each message says until a hospital changes it.

Nothing medical goes in any of them. A text message lies on a locked screen for anybody in the
room to read, so it says that a report is ready and never what is in it.
"""

import re
from dataclasses import dataclass

from django.utils.translation import gettext_lazy as _


@dataclass(frozen=True)
class Event:
    key: str
    label: str
    words: tuple  # what can go between { }
    subject: str
    body: str
    #: Channels it goes out on before anybody has chosen.
    starts_on: tuple = ("sms", "email")
    about: str = ""


ALWAYS = ("patient", "hospital", "phone")

EVENTS = {
    event.key: event
    for event in (
        Event(
            "pharmacy_receipt",
            _("Pharmacy bill"),
            ("number", "total", "link"),
            "Your bill {number}",
            "{hospital}: your bill {number}, {total} taka. See it here: {link}",
            starts_on=("sms",),
            about=_("Sent from the till when the person at it presses Send by SMS."),
        ),
        Event(
            "appointment_booked",
            _("Appointment booked"),
            ("doctor", "date", "time", "branch"),
            "Your appointment on {date}",
            "{patient}, you are booked with {doctor} on {date} at {time}, {branch}. {hospital} {phone}",
        ),
        Event(
            "appointment_moved",
            _("Appointment moved"),
            ("doctor", "date", "time", "branch"),
            "Your appointment is now on {date}",
            "{patient}, your appointment with {doctor} is now on {date} at {time}, {branch}. "
            "{hospital} {phone}",
        ),
        Event(
            "appointment_cancelled",
            _("Appointment cancelled"),
            ("doctor", "date", "time", "branch"),
            "Your appointment on {date} is cancelled",
            "{patient}, your appointment with {doctor} on {date} at {time} is cancelled. "
            "{hospital} {phone}",
        ),
        Event(
            "appointment_reminder",
            _("Appointment reminder"),
            ("doctor", "date", "time", "branch"),
            "Reminder: your appointment on {date}",
            "Reminder: {patient} has an appointment with {doctor} on {date} at {time} at {branch}. "
            "{hospital} {phone}",
            about=_("A day before, and again two hours before."),
        ),
        Event(
            "report_ready",
            _("Report ready"),
            ("report", "number"),
            "Your report is ready",
            "{patient}, your {report} {number} is ready. {hospital} {phone}",
        ),
        Event(
            "admitted",
            _("Admitted"),
            ("number", "ward", "bed"),
            "Admitted to {hospital}",
            "{patient} has been admitted to {hospital}, {ward}, bed {bed}. Admission {number}. {phone}",
            starts_on=(),
            about=_("Goes to the patient's own number, which a relative may be holding."),
        ),
        Event(
            "discharged",
            _("Gone home"),
            ("number",),
            "Thank you from {hospital}",
            "{patient}, we wish you well. If you feel worse, or have a question about your medicines, "
            "call {phone}. {hospital}",
            about=_("Never sent when a patient has died."),
        ),
        Event(
            "dues",
            _("Bill not paid"),
            ("bill", "amount", "date"),
            "Bill {bill}: {amount} to pay",
            "{patient}, {amount} is still to be paid on bill {bill} of {date}. {hospital} {phone}",
            starts_on=(),
            about=_("A week after the bill, then every two weeks, three times at most."),
        ),
        Event(
            "birthday",
            _("Birthday"),
            (),
            "Happy birthday from {hospital}",
            "Happy birthday, {patient}! From everybody at {hospital}.",
            starts_on=(),
        ),
        Event(
            "portal_code",
            _("Code for the patient portal"),
            ("code",),
            "Your code for {hospital}",
            "{code} is your code for {hospital}. It works for 10 minutes. Nobody from the hospital will "
            "ask you for it.",
            about=_("Sent at once, and the code is not kept."),
        ),
    )
}

PLACE = re.compile(r"\{(\w+)\}")


def unknown_words(event, text):
    known = {*ALWAYS, *EVENTS[event].words}
    return sorted({word for word in PLACE.findall(text or "") if word not in known})


def fill(text, values):
    """Put the values in. Not `str.format`, which would let a template read attributes."""
    return re.sub(r" {2,}", " ", PLACE.sub(lambda m: str(values.get(m.group(1), "")), text)).strip()


#: The plain alphabet a text message is written in. One letter outside it and the whole
#: message is sent in a wider one, with room for less than half as much.
NARROW = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?¡ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "ÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
TWICE = set("^{}\\[~]|€")


def sms_parts(text):
    """How many messages the network will charge for."""
    if all(letter in NARROW or letter in TWICE for letter in text):
        length, one, many = len(text) + sum(letter in TWICE for letter in text), 160, 153
    else:
        length, one, many = len(text.encode("utf-16-le")) // 2, 70, 67
    return 1 if length <= one else -(-length // many)
