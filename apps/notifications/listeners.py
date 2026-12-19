"""What is sent, and who is told, when something happens elsewhere."""

from django.urls import reverse
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from apps.core.events import listen
from apps.core.tenancy import tenant_context

from . import outbox, staff

HANDLERS = {}


def on(*events):
    def keep(function):
        for event in events:
            HANDLERS[event] = function
        return function

    return keep


@listen
def pass_on(event, thing, **about):
    handler = HANDLERS.get(event)
    if handler is not None:
        with tenant_context(thing.tenant):
            handler(event, thing, **about)


# ------------------------------------------------------------------ to patients


@on("appointment_booked", "appointment_moved", "appointment_cancelled")
def appointment(event, appointment, **_about):
    if event == "appointment_booked" and appointment.source == "walk_in":
        return  # they are standing at the desk
    outbox.queue(event, patient=appointment.patient, values=outbox.appointment_values(appointment))


@on("lab_released")
def lab_released(_event, order, **_about):
    outbox.queue(
        "report_ready",
        patient=order.patient,
        values={"report": _("laboratory report"), "number": order.number},
        key=f"lab:{order.pk}",
    )
    critical = order.has_critical
    _tell_doctor(
        order,
        _("Critical result: %(number)s, %(name)s") if critical else _("Result: %(number)s, %(name)s"),
        urgent=critical,
    )


@on("imaging_reported")
def imaging_reported(_event, study, *, critical=False, **_about):
    outbox.queue(
        "report_ready",
        patient=study.patient,
        values={"report": _("imaging report"), "number": study.number},
        key=f"imaging:{study.pk}",
    )
    _tell_doctor(
        study,
        _("Urgent finding: %(number)s, %(name)s") if critical else _("Reported: %(number)s, %(name)s"),
        urgent=critical,
    )


def _tell_doctor(order, text, *, urgent):
    """Whoever asked for it."""
    if order.doctor_id:
        staff.tell(
            [order.doctor.user],
            text % {"number": order.number, "name": order.patient.full_name},
            url=order.get_absolute_url(),
            urgent=urgent,
        )


@on("admitted")
def admitted(_event, admission, *, bed, **_about):
    outbox.queue(
        "admitted",
        patient=admission.patient,
        values={"number": admission.number, "ward": bed.room.ward.name, "bed": bed.number},
        key=f"admitted:{admission.pk}",
    )


@on("discharged")
def discharged(_event, admission, **_about):
    if admission.outcome == "died":
        return
    outbox.queue(
        "discharged",
        patient=admission.patient,
        values={"number": admission.number},
        key=f"discharged:{admission.pk}",
    )


# --------------------------------------------------------------------- to staff


@on("leave_asked")
def leave_asked(_event, leave, **_about):
    """Their manager if they have one who signs in, and HR otherwise."""
    manager = leave.employee.manager
    people = [manager.user] if manager and manager.user_id else staff.holders("hrm.approve_leaveapplication")
    staff.tell(
        people,
        _("%(name)s asks for leave from %(day)s")
        % {"name": leave.employee.full_name, "day": date_format(leave.from_date, "j M")},
        url=reverse("hrm:leave", args=[leave.pk]),
        but=leave.employee.user,
    )


@on("leave_decided")
def leave_decided(_event, leave, *, approved, **_about):
    text = _("Your leave from %(day)s is approved") if approved else _("Your leave from %(day)s is refused")
    staff.tell(
        [leave.employee.user],
        text % {"day": date_format(leave.from_date, "j M")},
        url=reverse("hrm:me"),
        but=leave.decided_by,
    )


@on("discount_asked")
def discount_asked(_event, bill, *, actor=None, **_about):
    staff.tell(
        staff.holders("billing.approve_bill"),
        _("%(name)s: a discount of %(amount)s needs approval")
        % {"name": bill.patient.full_name, "amount": bill.discount_asked},
        url=bill.get_absolute_url(),
        key=f"discount:{bill.pk}",
        but=actor,
    )


@on("refund_asked")
def refund_asked(_event, refund, **_about):
    staff.tell(
        staff.holders("billing.approve_refund"),
        _("%(name)s: a refund of %(amount)s needs approval")
        % {"name": refund.patient.full_name, "amount": refund.amount},
        url=reverse("billing:refunds"),
        key=f"refund:{refund.pk}",
        but=refund.asked_by,
    )


@on("booked_online")
def booked_online(_event, appointment, **_about):
    """The doctor sees it among their patients. Reception is who can ring about it."""
    staff.tell(
        staff.holders("appointments.add_waitinglistentry"),
        _("%(name)s booked online with %(doctor)s for %(when)s")
        % {
            "name": appointment.patient.full_name,
            "doctor": appointment.doctor.display_name,
            "when": date_format(appointment.day, "j M"),
        },
        url=appointment.get_absolute_url(),
    )


@on("paid_online")
def paid_online(_event, payment, **_about):
    staff.tell(
        staff.holders("billing.check_cashshift"),
        _("%(name)s paid %(amount)s online") % {"name": payment.patient.full_name, "amount": payment.amount},
        url=reverse("billing:receipt", args=[payment.receipt_id]),
    )


@on("payment_held")
def payment_held(_event, payment, **_about):
    staff.tell(
        staff.holders("portal.change_onlinepayment"),
        _("An online payment from %(name)s needs looking at") % {"name": payment.patient.full_name},
        url=payment.get_absolute_url(),
        urgent=True,
    )
