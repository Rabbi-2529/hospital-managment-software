"""Paying a bill from home."""

import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.billing import cash, ledger
from apps.billing.models import Bill
from apps.core.events import announce
from apps.core.numbered import money
from apps.core.tenancy import tenant_context

from . import gateways
from .models import OnlinePayment, PayState, PortalCode, PortalSetting

log = logging.getLogger(__name__)

#: After this long nobody is still typing their card number.
GIVE_UP = timedelta(hours=24)


def start(*, account, bill, back):
    """Begin one payment for the whole of what is owed. `back(payment)` is where they return to."""
    setting = PortalSetting.objects.first()
    if setting is None or not setting.can_pay:
        raise gateways.PaymentError(_("Paying online is not set up here."))
    with transaction.atomic():
        bill = ledger.refresh(ledger.lock_bill(bill))
        if bill.due <= 0 or bill.is_draft:
            raise gateways.PaymentError(_("There is nothing to pay on that bill."))
        payment = OnlinePayment.objects.create(
            tenant=bill.tenant,
            account=account,
            patient=bill.patient,
            bill=bill,
            amount=bill.due,
            currency=setting.currency.upper(),
            pay_by=setting.pay_by,
            is_live=setting.pay_live,
        )
    # Outside the transaction, and the view is not in one either: the bill must not stay locked
    # while we wait for somebody else, and the row has to be there whatever happens next.
    try:
        page, payment.session_ref = gateways.gateway_for(setting).start(payment, back(payment))
    except gateways.PaymentError as exc:
        payment.state, payment.error = PayState.FAILED, str(exc)[:250]
        payment.save(update_fields=["state", "error", "updated_at"])
        raise
    payment.save(update_fields=["session_ref", "updated_at"])
    return page


def settle(payment):
    """Ask the company, and write down what it says. Safe to call any number of times."""
    with tenant_context(payment.tenant):
        if payment.state in (PayState.PAID, PayState.HELD):
            return payment
        setting = PortalSetting.objects.first()
        if setting is None or not setting.pay_secret:
            return payment
        found = gateways.gateway_for(setting, payment.pay_by, payment.is_live).check(payment)
        with transaction.atomic():
            payment = (
                OnlinePayment.objects.select_for_update(of=("self",))
                .select_related("bill", "patient")
                .get(pk=payment.pk)
            )
            if payment.state in (PayState.PAID, PayState.HELD):
                return payment  # the other of the two ways back got here first
            payment.checked_at = timezone.now()
            payment.their_ref = (found.reference or "")[:120]
            if found.paid:
                _paid(payment, found, setting)
            elif found.paid is False or timezone.now() - payment.created_at > GIVE_UP:
                payment.state, payment.error = (
                    PayState.FAILED,
                    (found.error or _("It was not finished."))[:250],
                )
            payment.save()
        if payment.state == PayState.PAID:
            announce("paid_online", payment)
        elif payment.state == PayState.HELD:
            announce("payment_held", payment)
        return payment


def _paid(payment, found, setting):
    same = money(found.amount) == payment.amount and found.currency.upper() == payment.currency
    payment.paid_at = timezone.now()
    payment.they_say, payment.their_currency = money(found.amount), found.currency.upper()[:10]
    if found.held or not same or setting.pay_mode is None:
        payment.state = PayState.HELD
        payment.error = (
            found.error
            or (_("The company wants this one looked at before it is trusted.") if found.held else "")
            or (
                _("They say %(amount)s %(currency)s was paid, which is not what was asked for.")
                % {"amount": found.amount, "currency": found.currency}
                if not same
                else _("Choose how online payments show on receipts, then check it again.")
            )
        )[:250]
        return
    receipts = cash.take_online(
        patient=payment.patient,
        bill=payment.bill,
        amount=payment.amount,
        mode=setting.pay_mode,
        reference=payment.their_ref or payment.reference.hex,
        note=_("Paid online"),
    )
    payment.state, payment.error, payment.receipt = PayState.PAID, "", receipts[0]


def accept(payment, *, actor):
    """Somebody has looked at a held payment, and the money is there."""
    with tenant_context(payment.tenant), transaction.atomic():
        payment = (
            OnlinePayment.objects.select_for_update(of=("self",)).select_related("bill").get(pk=payment.pk)
        )
        setting = PortalSetting.objects.first()
        if payment.state != PayState.HELD or setting is None or setting.pay_mode is None:
            raise gateways.PaymentError(_("That cannot be accepted."))
        if payment.their_currency != payment.currency or not payment.they_say:
            raise gateways.PaymentError(
                _("It was not paid in %(currency)s. Give it back from the company's own site.")
                % {"currency": payment.currency}
            )
        receipts = cash.take_online(
            patient=payment.patient,
            bill=payment.bill,
            amount=payment.they_say,
            mode=setting.pay_mode,
            reference=payment.their_ref or payment.reference.hex,
            note=_("Paid online, accepted by %(name)s") % {"name": actor.full_name},
        )
        payment.state, payment.receipt = PayState.PAID, receipts[0]
        payment.save()
        return payment


def settle_open(tenant):
    """Ask about every payment somebody started and never came back from."""
    count = 0
    with tenant_context(tenant):
        rows = OnlinePayment.objects.filter(
            state=PayState.STARTED, created_at__lt=timezone.now() - timedelta(minutes=5)
        )
        for payment in rows.order_by("checked_at", "pk")[:50]:
            try:
                count += settle(payment).state == PayState.PAID
            except gateways.PaymentError:
                log.warning("Could not ask about payment %s", payment.pk)
    return count


def tidy(tenant):
    """Codes nobody can use any more. One for a new account holds the password they chose."""
    with tenant_context(tenant):
        PortalCode.objects.filter(expires_at__lt=timezone.now() - timedelta(days=1)).delete()


def owed(patients):
    """Bills these patients have something left to pay on."""
    return Bill.objects.owing().filter(patient__in=patients).select_related("patient").order_by("issued_at")
