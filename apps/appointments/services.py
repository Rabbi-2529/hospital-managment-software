"""Booking, rescheduling, and moving a patient through the OPD queue.

Everything that changes an appointment goes through here. Two reasons: the queue
transitions have an order that must hold whichever screen triggers them, and booking
has a race in it that only a locked transaction closes.
"""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.events import announce
from apps.core.tenancy import tenant_context

from .models import (
    OCCUPYING_STATUSES,
    Appointment,
    AppointmentSource,
    AppointmentStatus,
    Reminder,
    VisitKind,
    WaitingListEntry,
    default_reminder_times,
)
from .slots import find_slot


class BookingError(ValidationError):
    """Something about the booking does not hold. Carries a message for the user."""


def visit_kind_for(patient, doctor, when=None):
    """New consultation or follow-up?

    A return to the same doctor inside their follow-up window is a follow-up and is
    charged as one. Working it out here rather than asking the receptionist removes
    the commonest billing argument in an OPD.
    """
    when = when or timezone.now()
    window = timedelta(days=doctor.followup_days or 0)
    if not window:
        return VisitKind.NEW
    seen = (
        Appointment.objects.filter(
            patient=patient,
            doctor=doctor,
            status=AppointmentStatus.COMPLETED,
            start_at__gte=when - window,
            start_at__lte=when,
        )
        .order_by("-start_at")
        .first()
    )
    return VisitKind.FOLLOWUP if seen else VisitKind.NEW


@transaction.atomic
def book(
    *,
    tenant,
    patient,
    doctor,
    branch,
    start_at,
    actor=None,
    source=AppointmentSource.COUNTER,
    reason="",
    visit_kind=None,
    follows=None,
    department=None,
    with_reminders=True,
):
    """Make an appointment, or refuse with a reason a receptionist can act on.

    The check-then-insert in here is a genuine race: two receptionists on the last
    free slot both count one taken, both see room, and both save. So the day's rows
    for this doctor are locked first, and every check runs behind that lock.
    """
    with tenant_context(tenant):
        if patient.tenant_id != tenant.pk or doctor.tenant_id != tenant.pk:
            raise BookingError(_("That patient and doctor are not at the same hospital."))
        if not doctor.takes_appointments or not doctor.is_active or doctor.is_deleted:
            raise BookingError(_("%(doctor)s is not taking appointments.") % {"doctor": doctor})

        day = timezone.localtime(start_at).date()
        # The lock. Everything below counts rows this query covers, so holding it
        # until the insert is what makes the capacity check mean anything.
        list(
            Appointment.objects.select_for_update(of=("self",))
            .filter(doctor=doctor, start_at__date=day)
            .values_list("pk", flat=True)
        )

        slot = find_slot(doctor, start_at, branch)
        if slot is None:
            raise BookingError(_("%(doctor)s has no clinic at that time.") % {"doctor": doctor.display_name})
        if slot.is_past:
            raise BookingError(_("That time has already passed."))
        if slot.free <= 0:
            raise BookingError(_("That slot is full. Choose another time or use the waiting list."))

        # Two different clashes, and both happen for real.
        #
        # The same instant with anybody: the patient cannot be in two rooms at once.
        clash = (
            Appointment.objects.filter(patient=patient, status__in=OCCUPYING_STATUSES, start_at=start_at)
            .exclude(status=AppointmentStatus.NO_SHOW)
            .exists()
        )
        if clash:
            raise BookingError(_("This patient already has an appointment at that time."))

        # The same doctor twice in one day: almost always a double-clicked button or a
        # second receptionist booking the same phone call, and never what anybody
        # meant. Refusing sends them to the existing appointment, which is where the
        # change they actually wanted belongs.
        same_day = (
            Appointment.objects.filter(
                patient=patient, doctor=doctor, start_at__date=day, status__in=OCCUPYING_STATUSES
            )
            .exclude(status__in=(AppointmentStatus.NO_SHOW, AppointmentStatus.COMPLETED))
            .first()
        )
        if same_day is not None:
            raise BookingError(
                _("This patient is already booked with %(doctor)s that day, at %(time)s.")
                % {
                    "doctor": doctor.display_name,
                    "time": timezone.localtime(same_day.start_at).strftime("%H:%M"),
                }
            )

        kind = visit_kind or visit_kind_for(patient, doctor, start_at)
        appointment = Appointment.objects.create(
            tenant=tenant,
            patient=patient,
            doctor=doctor,
            branch=branch,
            department=department or doctor.department,
            start_at=slot.start,
            end_at=slot.end,
            source=source,
            visit_kind=kind,
            reason=reason,
            fee=doctor.fee_for(kind),
            follows=follows,
            booked_by=actor,
        )
        if with_reminders:
            queue_reminders(appointment)
        announce("appointment_booked", appointment)
        return appointment


@transaction.atomic
def reschedule(appointment, *, start_at, actor=None, reason=""):
    """Move an appointment, applying the same rules a new booking faces.

    Drag-to-reschedule on the calendar lands here. A dragged appointment that skipped
    the capacity and leave checks would be a hole straight through the slot engine.
    """
    if appointment.is_closed:
        raise BookingError(_("That appointment is finished and cannot be moved."))

    with tenant_context(appointment.tenant):
        day = timezone.localtime(start_at).date()
        list(
            Appointment.objects.select_for_update(of=("self",))
            .filter(doctor=appointment.doctor, start_at__date=day)
            .values_list("pk", flat=True)
        )

        slot = find_slot(appointment.doctor, start_at, appointment.branch)
        if slot is None:
            raise BookingError(_("There is no clinic at that time."))
        if slot.is_past:
            raise BookingError(_("That time has already passed."))
        # The appointment's own place in the slot is not an obstacle to itself.
        taken = slot.taken - (1 if appointment.start_at == slot.start else 0)
        if taken >= slot.capacity:
            raise BookingError(_("That slot is full."))

        was = appointment.start_at
        appointment.start_at = slot.start
        appointment.end_at = slot.end
        appointment.note = (
            f"{appointment.note}\n[{timezone.localdate()}] Moved from "
            f"{timezone.localtime(was):%d %b %H:%M}"
            f"{f': {reason}' if reason else ''}"
        ).strip()
        appointment.save(update_fields=["start_at", "end_at", "note", "updated_at"])

        # The old reminders refer to a time that is no longer true.
        appointment.reminders.filter(state=Reminder.State.QUEUED).delete()
        queue_reminders(appointment)
        announce("appointment_moved", appointment)
        return appointment


def cancel(appointment, *, actor=None, reason=""):
    if appointment.status in (AppointmentStatus.COMPLETED, AppointmentStatus.IN_CONSULTATION):
        raise BookingError(_("That consultation has already happened."))
    appointment.status = AppointmentStatus.CANCELLED
    appointment.cancelled_at = timezone.now()
    appointment.cancelled_by = actor
    appointment.cancel_reason = reason
    appointment.save(update_fields=["status", "cancelled_at", "cancelled_by", "cancel_reason", "updated_at"])
    appointment.reminders.filter(state=Reminder.State.QUEUED).update(state=Reminder.State.SKIPPED)
    announce("appointment_cancelled", appointment)
    return appointment


# ----------------------------------------------------------------- the queue


@transaction.atomic
def check_in(appointment, *, actor=None):
    """The patient has arrived. Give them a token and put them in the queue.

    Tokens restart daily per doctor per branch, which is what the number on the slip
    means to the person holding it. Allocating it under a lock for the same reason
    booking needs one: two arrivals at once must not be handed the same token.
    """
    if appointment.status in (AppointmentStatus.CANCELLED, AppointmentStatus.COMPLETED):
        raise BookingError(_("That appointment is closed."))
    if appointment.token_no:
        return appointment

    with tenant_context(appointment.tenant):
        day = appointment.day
        taken = (
            Appointment.objects.select_for_update(of=("self",))
            .filter(doctor=appointment.doctor, branch=appointment.branch, start_at__date=day)
            .aggregate(highest=Max("token_no"))["highest"]
            or 0
        )
        appointment.token_no = taken + 1
        appointment.status = AppointmentStatus.CHECKED_IN
        appointment.checked_in_at = timezone.now()
        appointment.save(update_fields=["token_no", "status", "checked_in_at", "updated_at"])
        return appointment


def call(appointment, *, actor=None):
    """Call the patient through to the room."""
    if appointment.status not in (AppointmentStatus.CHECKED_IN, AppointmentStatus.CALLED):
        raise BookingError(_("Only a waiting patient can be called."))
    appointment.status = AppointmentStatus.CALLED
    appointment.called_at = timezone.now()
    appointment.save(update_fields=["status", "called_at", "updated_at"])
    return appointment


def call_next(doctor, branch=None, day=None, actor=None):
    """Call whoever is next: lowest token among those waiting. None if nobody is."""
    queryset = Appointment.objects.for_queue(doctor, branch, day).waiting()
    nxt = queryset.order_by("token_no").first()
    return call(nxt, actor=actor) if nxt else None


def start_consultation(appointment, *, actor=None):
    if appointment.status not in (AppointmentStatus.CALLED, AppointmentStatus.CHECKED_IN):
        raise BookingError(_("The patient has to be called in first."))
    appointment.status = AppointmentStatus.IN_CONSULTATION
    appointment.started_at = timezone.now()
    if appointment.called_at is None:
        appointment.called_at = appointment.started_at
    appointment.save(update_fields=["status", "started_at", "called_at", "updated_at"])
    return appointment


def complete(appointment, *, actor=None):
    if appointment.is_closed:
        raise BookingError(_("That appointment is already closed."))
    appointment.status = AppointmentStatus.COMPLETED
    appointment.completed_at = timezone.now()
    if appointment.started_at is None:
        appointment.started_at = appointment.completed_at
    appointment.save(update_fields=["status", "completed_at", "started_at", "updated_at"])
    appointment.reminders.filter(state=Reminder.State.QUEUED).update(state=Reminder.State.SKIPPED)
    return appointment


def mark_no_show(appointment, *, actor=None):
    """They did not come. The slot stays spent, because the time was held for them."""
    if appointment.is_closed:
        raise BookingError(_("That appointment is already closed."))
    appointment.status = AppointmentStatus.NO_SHOW
    appointment.save(update_fields=["status", "updated_at"])
    appointment.reminders.filter(state=Reminder.State.QUEUED).update(state=Reminder.State.SKIPPED)
    return appointment


def book_followup(appointment, *, start_at, actor=None, reason=""):
    """Book the next visit in a course, linked to the one it follows."""
    return book(
        tenant=appointment.tenant,
        patient=appointment.patient,
        doctor=appointment.doctor,
        branch=appointment.branch,
        start_at=start_at,
        actor=actor,
        source=AppointmentSource.FOLLOWUP,
        reason=reason or appointment.reason,
        visit_kind=VisitKind.FOLLOWUP,
        follows=appointment,
    )


# ------------------------------------------------------------ the waiting list


def add_to_waiting_list(
    *, tenant, patient, doctor, branch, wanted_from=None, wanted_to=None, note="", actor=None
):
    with tenant_context(tenant):
        return WaitingListEntry.objects.create(
            tenant=tenant,
            patient=patient,
            doctor=doctor,
            branch=branch,
            wanted_from=wanted_from or timezone.localdate(),
            wanted_to=wanted_to,
            note=note,
            added_by=actor,
        )


def book_from_waiting_list(entry, *, start_at, actor=None):
    appointment = book(
        tenant=entry.tenant,
        patient=entry.patient,
        doctor=entry.doctor,
        branch=entry.branch,
        start_at=start_at,
        actor=actor,
        source=AppointmentSource.COUNTER,
        reason=entry.note,
    )
    entry.state = WaitingListEntry.State.BOOKED
    entry.appointment = appointment
    entry.save(update_fields=["state", "appointment", "updated_at"])
    return appointment


# ---------------------------------------------------------------- reminders


def reminder_body(appointment):
    local = timezone.localtime(appointment.start_at)
    return _("Reminder: %(patient)s has an appointment with %(doctor)s on %(when)s at %(branch)s.") % {
        "patient": appointment.patient.full_name,
        "doctor": appointment.doctor.display_name,
        "when": local.strftime("%d %b %Y, %H:%M"),
        "branch": appointment.branch.name,
    }


def queue_reminders(appointment):
    """Put this appointment's reminders on the queue.

    `default_reminder_times` has already dropped any moment that has gone, and a
    patient with no phone and no email gets no rows at all -- a reminder nobody can
    receive is a lie told to whoever reads the appointment later.
    """
    patient = appointment.patient
    made = []
    for send_at in default_reminder_times(appointment.start_at):
        for channel, to in (
            (Reminder.Channel.SMS, patient.phone),
            (Reminder.Channel.EMAIL, patient.email),
        ):
            if not to:
                continue
            reminder, created = Reminder.objects.get_or_create(
                tenant=appointment.tenant,
                appointment=appointment,
                channel=channel,
                send_at=send_at,
                defaults={"to": to, "body": reminder_body(appointment)},
            )
            if created:
                made.append(reminder)
    return made
