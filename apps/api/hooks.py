"""Telling other people's systems that something happened.

What is to be said is written down in the same transaction as the thing itself, so there is
never a message about a booking that was rolled back, nor a booking nobody was told of. It is
sent afterwards by a job, and tried again for a day and a half. A receiver may get one twice, and
tells by its `id`.
"""

import hashlib
import hmac
import json
import logging
import secrets
import time
import uuid
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.core.tenancy import require_current_tenant, tenant_context
from apps.notifications import staff, wire

from .events import EVENTS
from .models import Delivery, DeliveryState, Webhook

log = logging.getLogger(__name__)

#: How long to wait after each failure. After the last of them it is given up.
WAITS = tuple(timedelta(minutes=m) for m in (1, 5, 30, 120, 360, 720, 720))
#: An address that has answered nothing for this long is switched off, and somebody is told.
GIVE_UP_AFTER = timedelta(days=3)
#: One still going after this long was cut off by a restart.
STUCK = timedelta(minutes=10)
KEEP_FOR = timedelta(days=30)
PING = "test.ping"


def new_secret():
    return f"whsec_{secrets.token_urlsafe(32)}"


def _body(uid, event, data):
    said = {
        "id": str(uid),
        "event": event,
        "created_at": timezone.now().isoformat(),
        "hospital": require_current_tenant().slug,
        "data": data,
    }
    return json.dumps(said, separators=(",", ":"))


def _queue(hook, event, data):
    uid = uuid.uuid4()
    return Delivery.objects.create(webhook=hook, uid=uid, event=event, body=_body(uid, event, data))


def write_down(event, thing):
    """One delivery for each webhook that asked about this."""
    route = EVENTS[event].route
    data = {
        "type": thing._meta.model_name,
        "id": thing.pk,
        "url": reverse(f"api:{route}-detail", args=[thing.pk]),
    }
    hospital = require_current_tenant()
    if not hospital.can("api"):
        return []
    return [
        _queue(hook, event, data) for hook in Webhook.objects.filter(is_active=True) if event in hook.events
    ]


def signature(secret, body, at):
    """`t=<when>,v1=<hmac>`. The time is signed too, so an old message cannot be played again."""
    mark = hmac.new(secret.encode(), f"{at}.{body}".encode(), hashlib.sha256).hexdigest()
    return f"t={at},v1={mark}"


def _post(delivery):
    """(status or None, what went wrong or "")."""
    hook = delivery.webhook
    headers = {
        "HMS-Event": delivery.event,
        "HMS-Delivery": str(delivery.uid),
        "HMS-Signature": signature(hook.secret, delivery.body, int(time.time())),
    }
    try:
        answer = wire.request("POST", hook.url, text=delivery.body, headers=headers)
    except wire.WireError as exc:
        return None, str(exc)[:250]
    return answer.status, "" if answer.ok else _("It answered %(status)s.") % {"status": answer.status}


def deliver(delivery):
    """Try one now. Whatever comes of it is on the row when this returns."""
    claimed = Delivery.objects.filter(pk=delivery.pk, state=DeliveryState.WAITING).update(
        state=DeliveryState.SENDING, updated_at=timezone.now()
    )
    delivery.refresh_from_db()
    if not claimed:
        return delivery
    delivery.tries += 1
    try:
        delivery.status, delivery.error = _post(delivery)
    except Exception:
        log.exception("Webhook delivery %s broke", delivery.pk)
        delivery.status, delivery.error = None, _("Something broke on our side.")
    now = timezone.now()
    if not delivery.error:
        delivery.state, delivery.done_at = DeliveryState.DONE, now
    elif delivery.tries <= len(WAITS) and delivery.event != PING:
        delivery.state, delivery.send_at = DeliveryState.WAITING, now + WAITS[delivery.tries - 1]
    else:
        delivery.state = DeliveryState.FAILED
    delivery.save(update_fields=["state", "tries", "status", "error", "send_at", "done_at", "updated_at"])
    _note(delivery.webhook, worked=not delivery.error)
    return delivery


def _note(hook, *, worked):
    rows, now = Webhook.objects.filter(pk=hook.pk), timezone.now()
    if worked:
        rows.exclude(failing_since=None).update(failing_since=None, updated_at=now)
        return
    rows.filter(failing_since=None).update(failing_since=now, updated_at=now)
    if rows.filter(is_active=True, failing_since__lt=now - GIVE_UP_AFTER).update(is_active=False):
        Delivery.objects.filter(webhook=hook, state=DeliveryState.WAITING).update(
            state=DeliveryState.FAILED, error=_("The webhook was switched off.")
        )
        staff.tell(
            staff.holders("api.change_webhook"),
            _("The webhook %(name)s has not answered for three days and was switched off.")
            % {"name": hook.name},
            url=hook.get_absolute_url(),
            key=f"webhook:{hook.pk}",
            urgent=True,
        )


def ping(hook):
    """A test, sent while somebody waits."""
    return deliver(_queue(hook, PING, {"type": "test"}))


def send_again(delivery):
    Delivery.objects.filter(
        pk=delivery.pk, state__in=(DeliveryState.FAILED, DeliveryState.WAITING, DeliveryState.DONE)
    ).update(state=DeliveryState.WAITING, tries=0, send_at=timezone.now())
    return deliver(delivery)


def send_waiting(tenant, limit=500):
    """Everything due for one hospital. Returns (delivered, not delivered)."""
    done = failed = 0
    with tenant_context(tenant):
        now = timezone.now()
        Delivery.objects.filter(state=DeliveryState.SENDING, updated_at__lt=now - STUCK).update(
            state=DeliveryState.WAITING, send_at=now
        )
        Delivery.objects.filter(created_at__lt=now - KEEP_FOR).exclude(state=DeliveryState.WAITING).delete()
        if not tenant.can("api"):
            return 0, 0
        quiet = set()  # one that does not answer must not keep the others waiting each time
        due = Delivery.objects.filter(state=DeliveryState.WAITING, send_at__lte=now, webhook__is_active=True)
        for delivery in due.select_related("webhook").order_by("send_at", "pk")[:limit]:
            if delivery.webhook_id in quiet:
                continue
            if deliver(delivery).state == DeliveryState.DONE:
                done += 1
            else:
                failed += 1
                quiet.add(delivery.webhook_id)
    return done, failed
