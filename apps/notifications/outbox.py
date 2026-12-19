"""Writing messages down, and sending what has been written."""

import logging
from datetime import timedelta

from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext_lazy as _

from apps.branding.services import get_site_identity
from apps.core.tenancy import require_current_tenant, tenant_context

from . import channels
from .models import Channel, Message, MessageState, MessageTemplate
from .wording import EVENTS, fill

log = logging.getLogger(__name__)

#: How long to wait after each failure. After the last of them it is given up.
WAITS = (timedelta(minutes=5), timedelta(minutes=30), timedelta(hours=3))
#: A message still going after this long was cut off by a restart.
STUCK = timedelta(minutes=15)


def wording_for(event, channel):
    """(subject, body), or None when it does not go out that way."""
    own = MessageTemplate.objects.filter(event=event, channel=channel).first()
    if own is not None:
        return (own.subject, own.body) if own.is_active else None
    standard = EVENTS[event]
    return (standard.subject, standard.body) if channel in standard.starts_on else None


def may_write_to(patient):
    return not (patient.is_deceased or patient.is_merged or patient.is_deleted)


def common_values(tenant, patient=None):
    site = get_site_identity(tenant)
    return {
        "hospital": site.site_name if site else tenant.name,
        "phone": (site and (site.hotline or site.phone)) or tenant.phone,
        "patient": patient.full_name if patient else "",
    }


def appointment_values(appointment):
    start = timezone.localtime(appointment.start_at)
    return {
        "doctor": appointment.doctor.display_name,
        "date": date_format(start, "j M Y"),
        "time": date_format(start, "g:i A"),
        "branch": appointment.branch.name,
    }


def write(event, channel, *, patient, values, to="", key="", send_at=None):
    """One message on one channel, or None when it does not go out that way.

    What cannot go is written down too, with the reason. "We have no SMS gateway" is an
    answer to "was the patient told?", and an empty log is not.
    """
    tenant = require_current_tenant()
    wording = wording_for(event, channel)
    if wording is None or (patient is not None and not may_write_to(patient)):
        return None
    # A shop customer who is not a patient is written to at the number they gave.
    if patient is not None:
        to = to or (patient.email if channel == Channel.EMAIL else patient.phone)
    if not to:
        return None
    if key and (already := Message.objects.filter(key=key, channel=channel).first()):
        return already
    values = {**common_values(tenant, patient), **values}
    state, error = MessageState.QUEUED, ""
    choice = getattr(patient, "contact_choice", None)
    if choice is not None and not choice.allows(channel, event):
        state, error = MessageState.SKIPPED, _("They asked not to be sent this.")
    elif not channels.can_send(channel):
        state, error = MessageState.SKIPPED, _("No gateway is set up for it.")
    return Message.objects.create(
        tenant=tenant,
        event=event,
        channel=channel,
        patient=patient,
        to=to,
        subject=fill(wording[0], values)[:150] if channel == Channel.EMAIL else "",
        body=fill(wording[1], values),
        state=state,
        error=str(error),
        key=key,
        send_at=send_at or timezone.now(),
    )


def queue(event, *, patient, values=None, key=""):
    """The same thing on every channel it goes out on."""
    made = [write(event, channel, patient=patient, values=values or {}, key=key) for channel in Channel]
    return [message for message in made if message is not None]


def deliver(message, text=None):
    """Send one message now. Whatever comes of it is on the row when this returns."""
    claimed = Message.objects.filter(pk=message.pk, state=MessageState.QUEUED).update(
        state=MessageState.SENDING, updated_at=timezone.now()
    )
    message.refresh_from_db()
    if not claimed:
        return message
    message.tries += 1
    try:
        message.reference = str(channels.send(message, text))[:120]
    except channels.SendError as exc:
        message.error = str(exc)[:250]
        if exc.again and text is None and message.tries <= len(WAITS):
            message.state = MessageState.QUEUED
            message.send_at = timezone.now() + WAITS[message.tries - 1]
        else:
            message.state = MessageState.FAILED
    except Exception:
        log.exception("Sending message %s broke", message.pk)
        message.state, message.error = MessageState.FAILED, str(_("Something broke on our side."))
    else:
        message.state, message.error, message.sent_at = MessageState.SENT, "", timezone.now()
    message.save(update_fields=["state", "tries", "error", "reference", "send_at", "sent_at", "updated_at"])
    return message


def send_code(*, channel, to, code):
    """A code for the portal. It goes at once, and what is kept does not hold it."""
    tenant = require_current_tenant()
    wording = wording_for("portal_code", channel) or (
        EVENTS["portal_code"].subject,
        EVENTS["portal_code"].body,
    )
    values = common_values(tenant)
    text = fill(wording[1], {**values, "code": code})
    message = Message.objects.create(
        tenant=tenant,
        event="portal_code",
        channel=channel,
        to=to,
        subject=fill(wording[0], values)[:150] if channel == Channel.EMAIL else "",
        body=fill(wording[1], {**values, "code": "******"}),
    )
    return deliver(message, text)


def send_again(message):
    """Somebody has fixed the number, or the gateway, and wants it tried once more."""
    if not message.can_go_again:
        return message
    Message.objects.filter(pk=message.pk).update(
        state=MessageState.QUEUED, tries=0, error="", send_at=timezone.now()
    )
    message.refresh_from_db()
    return deliver(message)


def send_waiting(tenant, limit=200):
    """Everything due for one hospital. Returns (sent, not sent)."""
    sent = failed = 0
    with tenant_context(tenant):
        Message.objects.filter(state=MessageState.SENDING, updated_at__lt=timezone.now() - STUCK).update(
            state=MessageState.FAILED, error=str(_("Cut off half way. It may have arrived."))
        )
        Message.objects.filter(
            event="appointment_reminder",
            state=MessageState.QUEUED,
            send_at__lt=timezone.now() - timedelta(days=1),
        ).update(state=MessageState.FAILED, error=str(_("Too late for a reminder.")))
        # Reminders are not sent from here. `send_appointment_reminders` tries them again itself,
        # because only it knows whether the appointment still stands.
        due = Message.objects.due().exclude(event="appointment_reminder")
        for message in due.order_by("send_at")[:limit]:
            deliver(message)
            sent += message.state == MessageState.SENT
            failed += message.state != MessageState.SENT
    return sent, failed
