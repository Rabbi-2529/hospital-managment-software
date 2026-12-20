"""Shop customers: their account, the dues they bring in, quotations, and the bill by SMS.

What a customer owes is never stored: it is what their sales left on account, less what
they paid in and what came back off the account (`Customer.balance`).
"""

from datetime import timedelta
from decimal import Decimal

from django.core import signing
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.billing import cash
from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries, PaymentKind

from . import offers
from .models import Customer, CustomerPayment, Quotation, SaleReturn, StockLevel, money
from .selling import round_to
from .stock import PharmacyError

#: How long a quotation holds unless the till says otherwise.
QUOTATION_DAYS = 7
RECEIPT_SALT = "pharmacy.receipt"


# ------------------------------------------------------------------ the till's view


def find(term, limit=8):
    """Customers whose name or phone has every word typed."""
    customers = Customer.objects.active()
    for word in (term or "").split():
        customers = customers.filter(Q(name__icontains=word) | Q(phone__icontains=word))
    return customers.select_related("patient")[:limit]


def as_row(customer, store):
    """A customer as the till shows and prices them."""
    balance = customer.balance
    return {
        "id": customer.pk,
        "name": customer.name,
        "phone": customer.phone,
        "patient": customer.patient.mrn if customer.patient_id else "",
        "discount": str(customer.discount_percent),
        "owes": str(balance),
        "limit": str(customer.credit_limit),
        "room": str(max(money(customer.credit_limit - balance), Decimal(0))),
        "points": customer.points,
        "pointValue": str(store.point_value),
    }


# ----------------------------------------------------------------------- dues


@transaction.atomic
def collect(customer, *, store, amount, mode, reference="", note="", actor=None):
    """Money brought in against what they owe. It goes in the drawer, so a register is open."""
    shift = cash.current_shift(actor)
    if shift is None:
        raise PharmacyError(_("Open the register first, so the money is counted against it."))
    amount = money(amount or 0)
    if amount <= 0:
        raise PharmacyError(_("A payment is more than nought."))
    if mode.kind == PaymentKind.CREDIT:
        raise PharmacyError(_("Choose how they are paying."))
    reference = (reference or "").strip()[:60]
    if mode.needs_reference and not reference:
        raise PharmacyError(_("%(mode)s needs a transaction number.") % {"mode": mode})
    with tenant_context(customer.tenant):
        customer = Customer.objects.select_for_update(of=("self",)).get(pk=customer.pk)
        owed = customer.balance
        if amount > owed:
            raise PharmacyError(_("%(name)s owes %(owed)s.") % {"name": customer.name, "owed": owed})
        return CustomerPayment.objects.create(
            tenant=customer.tenant,
            number=DocumentSeries.take("pharmacy_due", tenant=customer.tenant, branch=store.branch),
            customer=customer,
            store=store,
            amount=amount,
            mode=mode,
            reference=reference,
            note=(note or "").strip()[:200],
            shift=shift,
            received_by=actor,
        )


def ledger(customer):
    """Their account, oldest first: what each sale left on it, what came off, the balance after."""
    rows = []
    if customer.opening_due:
        opening = customer.opening_due
        what = _("Owed when they started") if opening > 0 else _("In credit when they started")
        rows.append((customer.created_at, "", "", what, max(opening, Decimal(0)), max(-opening, Decimal(0))))
    for sale in customer.sales.filter(due__gt=0):
        url = reverse("pharmacy:sale", args=[sale.pk])
        rows.append((sale.sold_at, sale.number, url, _("Left on account"), sale.due, 0))
    for payment in customer.payments.select_related("mode"):
        what = _("Paid, %(mode)s") % {"mode": payment.mode}
        rows.append((payment.received_at, payment.number, "", what, 0, payment.amount))
    for back in SaleReturn.objects.filter(sale__customer=customer, to_account__gt=0).select_related("sale"):
        what = _("Returned from %(sale)s") % {"sale": back.sale.number}
        url = reverse("pharmacy:sale", args=[back.sale_id])
        rows.append((back.returned_at, back.number, url, what, 0, back.to_account))
    rows.sort(key=lambda row: row[0])
    balance, out = Decimal(0), []
    for when, number, url, what, owed, paid in rows:
        balance += owed - paid
        out.append(
            {
                "when": when,
                "number": number,
                "url": url,
                "what": what,
                "owed": owed,
                "paid": paid,
                "balance": balance,
            }
        )
    return out


# ----------------------------------------------------------------- quotations


def estimate(store, lines):
    """What `lines` (as `till.read_lines` gives them) would cost off the shelves now.

    The same picking and pricing as a sale, without taking anything: first to expire, or
    the batch chosen; the line's discount on each batch; VAT and rounding on the whole.
    """
    priced, subtotal = [], Decimal(0)
    for line in lines:
        levels = StockLevel.objects.usable().filter(store=store, batch__medicine=line["medicine"])
        if line["batch"] is not None:
            levels = levels.filter(batch=line["batch"])
        wanted, amount, off = line["quantity"], Decimal(0), Decimal(0)
        for level in levels.select_related("batch").first_to_expire():
            units = min(level.quantity, wanted)
            full = money(level.batch.sale_price * units)
            cut = money(full * line["discount_percent"] / 100)
            amount, off, wanted = amount + full - cut, off + cut, wanted - units
            if not wanted:
                break
        if wanted:
            raise PharmacyError(
                _("Only %(n)d of %(medicine)s are on the shelves.")
                % {"n": line["quantity"] - wanted, "medicine": line["medicine"]}
            )
        priced.append({"amount": money(amount), "discount": money(off)})
        subtotal += amount
    vat = money(subtotal * store.vat_percent / 100)
    total = round_to(subtotal + vat, store.round_to)
    return priced, money(subtotal), vat, total


@transaction.atomic
def quote(store, data, *, actor=None):
    """Keep the till's basket as a numbered quotation the customer can take away."""
    from .till import read_lines

    rows = data.get("lines") or []
    lines = read_lines(rows)
    priced, subtotal, vat, total = estimate(store, lines)
    days = int(data.get("days") or QUOTATION_DAYS)
    if not 1 <= days <= 90:
        raise PharmacyError(_("A quotation holds for one to ninety days."))
    customer = None
    if data.get("customer"):
        customer = Customer.objects.active().filter(pk=data["customer"]).first()
    kept = []
    for row, line, price in zip(rows, lines, priced, strict=True):
        kept.append(
            {
                **{
                    key: row.get(key) for key in ("medicine", "count", "sold_as", "batch", "discount_percent")
                },
                "name": line["medicine"].label,
                "units": line["quantity"],
                "amount": str(price["amount"]),
                "discount": str(price["discount"]),
            }
        )
    return Quotation.objects.create(
        tenant=store.tenant,
        number=DocumentSeries.take("quotation", tenant=store.tenant, branch=store.branch),
        store=store,
        customer=customer,
        customer_name=str(data.get("customer_name") or (customer.name if customer else ""))[:120],
        customer_phone=str(data.get("customer_phone") or (customer.phone if customer else ""))[:30],
        lines=kept,
        total=total,
        valid_until=timezone.localdate() + timedelta(days=days),
        made_by=actor,
    )


def quotation_sums(quotation):
    subtotal = sum((Decimal(row["amount"]) for row in quotation.lines), Decimal(0))
    return {"subtotal": money(subtotal), "vat": money(quotation.total - subtotal), "total": quotation.total}


def scanned_quotation(term):
    """A quotation's number, typed or scanned at the till, or None."""
    term = (term or "").strip().upper()
    if not term.startswith("QT"):
        return None
    return Quotation.objects.filter(number__iexact=term).select_related("customer").first()


def promotion_for(medicine, promotions):
    found = offers.best(medicine, promotions)
    return {"id": found.pk, "name": found.name, "percent": str(found.percent)} if found else None


# ------------------------------------------------------------- the bill by SMS


def receipt_token(sale):
    return signing.Signer(salt=RECEIPT_SALT).sign(f"{sale.tenant_id}.{sale.pk}")


def read_receipt_token(token):
    """(tenant id, sale id), or None for a link somebody made up or altered."""
    try:
        tenant_id, sale_id = signing.Signer(salt=RECEIPT_SALT).unsign(token).split(".")
        return int(tenant_id), int(sale_id)
    except (signing.BadSignature, ValueError):
        return None


def receipt_link(sale, request):
    return request.build_absolute_uri(reverse("pharmacy_receipt", args=[receipt_token(sale)]))


def text_receipt(sale, request, phone=""):
    """Queue an SMS with the link to the bill. Says why when it cannot go."""
    from apps.notifications.models import Channel
    from apps.notifications.outbox import write

    phone = (phone or sale.customer_phone or (sale.patient.phone if sale.patient_id else "")).strip()
    if not phone:
        raise PharmacyError(_("There is no phone number to send it to."))
    values = {"number": sale.number, "total": str(sale.total), "link": receipt_link(sale, request)}
    message = write(
        "pharmacy_receipt",
        Channel.SMS,
        patient=sale.patient,
        values=values,
        to=phone,
        key=f"rx-bill:{sale.pk}",
    )
    if message is None:
        raise PharmacyError(_("Bills by SMS are switched off in the message settings."))
    return message
