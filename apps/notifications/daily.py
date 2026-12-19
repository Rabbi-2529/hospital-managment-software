"""What goes out once a day, whether or not anybody does anything."""

from datetime import timedelta

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from apps.billing.models import Bill
from apps.core.tenancy import tenant_context
from apps.inventory.models import ItemLevel
from apps.patients.models import Patient
from apps.pharmacy import stock
from apps.pharmacy.models import Store

from . import outbox, staff
from .models import Channel, Message, MessageState

#: Days after the bill that somebody is reminded. Older than the last of them by a fortnight
#: is left alone, so switching this on does not text everybody who ever owed anything.
REMIND_AFTER = (7, 21, 35)


def goes_out(event):
    return any(outbox.wording_for(event, channel) for channel in Channel)


def birthdays(today):
    if not goes_out("birthday"):
        return 0
    day = Q(date_of_birth__month=today.month, date_of_birth__day=today.day)
    if (today.month, today.day) == (2, 28) and not _leap(today.year):
        day |= Q(date_of_birth__month=2, date_of_birth__day=29)
    people = Patient.objects.active().living().filter(day, dob_is_estimated=False)
    return sum(
        bool(outbox.queue("birthday", patient=patient, key=f"birthday:{patient.pk}:{today.year}"))
        for patient in people
    )


def _leap(year):
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def unpaid_bills(today):
    if not goes_out("dues"):
        return 0
    count = 0
    rows = Bill.objects.owing().filter(
        issued_at__date__lte=today - timedelta(days=REMIND_AFTER[0]),
        issued_at__date__gt=today - timedelta(days=REMIND_AFTER[-1] + 14),
    )
    for bill in rows.select_related("patient").prefetch_related("due_notes"):
        note = next(iter(bill.due_notes.all()), None)
        if note and note.promised_on and note.promised_on >= today:
            continue  # they have said when, and it is not then yet
        issued = timezone.localtime(bill.issued_at).date()
        turn = sum((today - issued).days >= days for days in REMIND_AFTER)
        count += bool(
            outbox.queue(
                "dues",
                patient=bill.patient,
                values={
                    "bill": bill.number,
                    "amount": f"{bill.due:,.2f}",
                    "date": date_format(issued, "j M Y"),
                },
                key=f"dues:{bill.pk}:{turn}",
            )
        )
    return count


def shelves():
    """Medicines and stores running low, for whoever orders more."""
    for store in Store.objects.filter(is_active=True):
        people = staff.holders("pharmacy.add_purchaseorder")
        if low := len(stock.low_stock(store)):
            staff.tell(
                people,
                _("%(store)s: %(n)s medicines are running low") % {"store": store.name, "n": low},
                url=reverse("pharmacy:home"),
                key=f"low:{store.pk}",
            )
        if soon := stock.expiring(store, days=30).count():
            staff.tell(
                people,
                _("%(store)s: %(n)s batches expire within 30 days") % {"store": store.name, "n": soon},
                url=reverse("pharmacy:home"),
                key=f"expiring:{store.pk}",
            )
    if low := ItemLevel.objects.low().count():
        staff.tell(
            staff.holders("inventory.adjust_itemlevel"),
            _("%(n)s store items are at or under their minimum") % {"n": low},
            url=reverse("inventory:home"),
            key="store-low",
        )


def messages_that_failed(today):
    since = timezone.now() - timedelta(days=1)
    if failed := Message.objects.filter(state=MessageState.FAILED, updated_at__gte=since).count():
        staff.tell(
            staff.holders("notifications.change_gateway"),
            _("%(n)s messages to patients did not go out") % {"n": failed},
            url=f"{reverse('notifications:messages')}?show=failed",
            key="messages-failed",
            urgent=True,
        )


def run(tenant, today=None):
    """Safe to run twice: each message has a key, and an unread notice is only brought up to date."""
    today = today or timezone.localdate()
    with tenant_context(tenant):
        written = birthdays(today) + unpaid_bills(today)
        shelves()
        messages_that_failed(today)
    return written
