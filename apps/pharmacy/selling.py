"""The counter: selling, dispensing to a prescription, and taking things back.

A price belongs to a batch, so the till cannot know the total until it knows which
batches the stock will come from. The counter page works that out the same way this file
does, and sends the total it showed. If the two differ -- somebody else sold the last of
the cheap box a moment ago -- the sale is refused rather than charged at a price nobody
was told.
"""

import re
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.emr.models import ConsultationStatus, Prescription
from apps.ipd.ward import allergy_conflicts
from apps.masters.models import DocumentSeries, DoseForm, Medicine, PaymentKind

from . import offers
from .models import (
    Customer,
    MoveKind,
    PackUnit,
    Quotation,
    Sale,
    SaleLine,
    SalePayment,
    SaleReturn,
    SaleReturnLine,
    StockLevel,
    money,
)
from .stock import PharmacyError, move, on_hand, take, take_batch

#: A prescription not brought in by now is not coming.
PRESCRIPTION_DAYS = 14


@transaction.atomic
def sell(
    store,
    lines,
    *,
    patient=None,
    customer_name="",
    customer_phone="",
    prescription=None,
    prescribed_by="",
    admission=None,
    discount=0,
    discount_reason=None,
    mode=None,
    reference="",
    tendered=None,
    expected_total=None,
    allergy_override="",
    payments=None,
    shift=None,
    rx_seen=False,
    customer=None,
    due=0,
    points=0,
    quotation=None,
    client_ref="",
    sold_at=None,
    offline=False,
    actor=None,
):
    """Sell `lines`, [{medicine, quantity, prescription_item}], off one store's shelves.

    The till adds to a line `sold_as` (piece, strip or box: the quantity is still in
    pieces), `batch` (one picked over the first to expire) and `discount_percent`; and
    pays with `payments`, [{mode, amount, reference}], instead of one `mode`. The store's
    VAT is added after the discounts, and the total rounded as the store says.

    A `customer` brings their usual discount, which needs no reason, as a running
    promotion does not; may leave `due` on their account, within their limit; spends
    `points`; and earns points on what they paid.

    The till gives each sale its own `client_ref`. A sale the till made without internet
    (`offline`) comes later, with the time it was really sold (`sold_at`).
    """
    lines = [line for line in lines if line.get("quantity")]
    if not lines:
        raise PharmacyError(_("Add at least one medicine."))
    if not store.sells:
        raise PharmacyError(_("%(store)s does not sell. Choose a pharmacy.") % {"store": store})
    tenant = store.tenant
    with tenant_context(tenant):
        if customer is not None:
            customer = Customer.objects.select_for_update(of=("self",)).get(pk=customer.pk)
            if not customer.is_active:
                raise PharmacyError(_("%(name)s's account is closed.") % {"name": customer.name})
            customer_name = customer_name or customer.name
            customer_phone = customer_phone or customer.phone
            if patient is None and admission is None and customer.patient_id:
                patient = customer.patient
        if admission is not None:
            patient = _check_admission(admission, patient)
        if prescription is not None:
            patient = patient or prescription.patient
            if prescription.patient_id != patient.pk:
                raise PharmacyError(_("That prescription is for somebody else."))
            prescribed_by = prescribed_by or prescription.doctor.display_name
        _check_controlled(lines, patient, customer_name, prescribed_by)
        allergy_note = _check_allergies(lines, patient, allergy_override)

        sale = Sale.objects.create(
            tenant=tenant,
            number=DocumentSeries.take("pharmacy_sale", tenant=tenant, branch=store.branch),
            store=store,
            patient=patient,
            customer_name=(customer_name or "").strip()[:120],
            customer_phone=(customer_phone or "").strip()[:30],
            prescription=prescription,
            prescribed_by=(prescribed_by or "").strip()[:160],
            admission=admission,
            allergy_note=allergy_note,
            sold_by=actor,
            shift=shift,
            rx_seen=bool(rx_seen),
            customer=customer,
            client_ref=(client_ref or "")[:40],
            sold_offline=bool(offline),
            **({"sold_at": sold_at} if sold_at is not None else {}),
        )
        subtotal = gross = free = Decimal(0)
        promotions = offers.running()
        for line in lines:
            item = line.get("prescription_item")
            if item is not None and (prescription is None or item.prescription_id != prescription.pk):
                raise PharmacyError(_("That line is from another prescription."))
            percent = Decimal(line.get("discount_percent") or 0)
            if not 0 <= percent <= 100:
                raise PharmacyError(_("A line's discount is between nought and a hundred per cent."))
            chosen = line.get("batch")
            if chosen is not None and chosen.medicine_id != line["medicine"].pk:
                raise PharmacyError(_("That batch is of another medicine."))
            picked = (
                take_batch(
                    store, chosen, line["quantity"], kind=MoveKind.SALE, reference=sale.number, actor=actor
                )
                if chosen is not None
                else take(
                    store,
                    line["medicine"],
                    line["quantity"],
                    kind=MoveKind.SALE,
                    reference=sale.number,
                    actor=actor,
                )
            )
            promotion = offers.best(line["medicine"], promotions) if percent else None
            for batch, units in picked:
                full = money(batch.sale_price * units)
                off = money(full * percent / 100)
                if promotion is not None:
                    free += money(full * min(percent, promotion.percent) / 100)
                row = SaleLine.objects.create(
                    tenant=tenant,
                    sale=sale,
                    medicine=line["medicine"],
                    batch=batch,
                    prescription_item=item,
                    quantity=units,
                    sold_as=line.get("sold_as") or PackUnit.PIECE,
                    unit_price=batch.sale_price,
                    unit_cost=batch.unit_cost,
                    discount=off,
                    amount=money(full - off),
                    promotion=promotion,
                )
                subtotal += row.amount
                gross += full

        sale.subtotal = money(subtotal)
        # The discounts on the lines and on the whole sale are one discount to the rules:
        # the same reason, the same ceiling, the same approval.
        given = money(gross - subtotal)
        if money(discount) > sale.subtotal:
            raise PharmacyError(_("That discount is more than the sale."))
        # A running promotion and a customer's usual discount need no reason. Only what
        # is given beyond them does.
        if customer is not None:
            free += money(sale.subtotal * customer.discount_percent / 100)
        beyond = max(given + money(discount) - money(free), Decimal(0))
        _check_discount(money(beyond), discount_reason, money(gross), admission, actor)
        sale.discount = money(discount)
        sale.discount_reason = discount_reason if (sale.discount or given) else None
        sale.vat = money((sale.subtotal - sale.discount) * store.vat_percent / 100)
        before = sale.subtotal - sale.discount + sale.vat
        sale.total = round_to(before, store.round_to)
        sale.rounding = money(sale.total - before)
        if expected_total is not None and money(expected_total) != sale.total:
            raise PharmacyError(
                _("The total is now %(now)s, not %(was)s. Check it with the customer and press again.")
                % {"now": sale.total, "was": money(expected_total)}
            )
        _spend_points(sale, customer, points)
        _leave_on_account(sale, customer, due)
        if admission is None and payments is not None:
            parts = _check_payments(sale, payments)
        elif admission is None:
            _check_payment(sale, mode, reference, tendered)
            parts = []
        else:
            parts = []
        if customer is not None:
            if store.points_per_100:
                sale.points_earned = int((sale.total - sale.points_paid) * store.points_per_100 / 100)
            customer.points = customer.points - sale.points_used + sale.points_earned
            customer.save(update_fields=["points", "updated_at"])
        sale.save()
        for part in parts:
            SalePayment.objects.create(tenant=tenant, sale=sale, **part)
        if prescription is not None:
            _mark_if_complete(prescription)
        if quotation is not None:
            _close_quotation(quotation, sale)
        return sale


def _spend_points(sale, customer, points):
    points = int(points or 0)
    if not points:
        return
    if points < 0 or customer is None:
        raise PharmacyError(_("Only a customer can spend points."))
    if not sale.store.point_value:
        raise PharmacyError(_("Points cannot be spent at %(store)s.") % {"store": sale.store})
    if points > customer.points:
        raise PharmacyError(_("%(name)s has %(n)d points.") % {"name": customer.name, "n": customer.points})
    value = money(points * sale.store.point_value)
    if value > sale.total:
        raise PharmacyError(_("Those points are worth more than the bill."))
    sale.points_used, sale.points_paid = points, value


def _leave_on_account(sale, customer, due):
    due = money(due or 0)
    if not due:
        return
    if due < 0 or customer is None:
        raise PharmacyError(_("Only a customer can leave something on account."))
    if due > sale.total - sale.points_paid:
        raise PharmacyError(_("That is more than the bill."))
    if due > customer.room:
        raise PharmacyError(
            _("%(name)s may owe up to %(limit)s and owes %(owed)s already.")
            % {"name": customer.name, "limit": customer.credit_limit, "owed": customer.balance}
        )
    sale.due = due


def _close_quotation(quotation, sale):
    quotation = Quotation.objects.select_for_update(of=("self",)).get(pk=quotation.pk)
    if quotation.sale_id:
        raise PharmacyError(_("Quotation %(number)s was sold already.") % {"number": quotation.number})
    if quotation.is_expired:
        raise PharmacyError(
            _("Quotation %(number)s ran out on %(day)s.")
            % {"number": quotation.number, "day": f"{quotation.valid_until:%d %b %Y}"}
        )
    quotation.sale = sale
    quotation.save(update_fields=["sale", "updated_at"])


def _check_admission(admission, patient):
    if patient is not None and patient.pk != admission.patient_id:
        raise PharmacyError(_("That admission is somebody else's."))
    if not admission.is_in_house:
        raise PharmacyError(_("They are no longer in the hospital."))
    if admission.is_bill_closed:
        raise PharmacyError(_("Their bill is closed. Ask billing to reopen it, or take payment here."))
    return admission.patient


def _check_controlled(lines, patient, customer_name, prescribed_by):
    """The register has to say who took it and who asked for it."""
    controlled = [line["medicine"] for line in lines if line["medicine"].is_controlled]
    if not controlled:
        return
    if patient is None and not (customer_name or "").strip():
        raise PharmacyError(
            _("%(medicine)s is a controlled drug. Enter who it is for.") % {"medicine": controlled[0]}
        )
    if not (prescribed_by or "").strip():
        raise PharmacyError(
            _("%(medicine)s is a controlled drug. Enter who prescribed it.") % {"medicine": controlled[0]}
        )


def _check_allergies(lines, patient, override):
    """Returns what was written about an allergy, when there was one to write about."""
    if patient is None:
        return ""
    hits = {
        f"{line['medicine']} ({allergy.substance})"
        for line in lines
        for allergy in allergy_conflicts(patient, medicine=line["medicine"])
    }
    override = (override or "").strip()[:200]
    if hits and not override:
        raise PharmacyError(
            _("Recorded allergy: %(names)s. Ask the doctor, then write what they said.")
            % {"names": ", ".join(sorted(hits))}
        )
    return override if hits else ""


def _check_discount(discount, reason, subtotal, admission, actor):
    if not discount:
        return money(0)
    if admission is not None:
        raise PharmacyError(_("Discounts on an inpatient bill are given on the bill."))
    if discount < 0 or discount > subtotal:
        raise PharmacyError(_("That discount is more than the sale."))
    if reason is None:
        raise PharmacyError(_("Say why there is a discount."))
    if discount > money(subtotal * reason.max_percent / 100):
        raise PharmacyError(
            _("%(reason)s allows up to %(percent)s%%.")
            % {"reason": reason, "percent": f"{reason.max_percent.normalize():f}"}
        )
    if reason.needs_approval and not (actor and actor.has_perm("pharmacy.approve_sale")):
        raise PharmacyError(_("%(reason)s needs somebody who can approve it.") % {"reason": reason})
    return discount


def round_to(amount, step):
    """`amount` to the nearest `step` (half a taka, a taka, five), or to the paisa."""
    if not step:
        return money(amount)
    return money((Decimal(amount) / step).quantize(Decimal(1), rounding=ROUND_HALF_UP) * step)


def _check_payments(sale, payments):
    """Several ways at once. Returns the parts to keep, the cash one net of change.

    Whatever is not cash cannot be more than the bill; cash may be, and the rest is change.
    """
    parts = [part for part in payments if part.get("amount")]
    payable = money(sale.total - sale.due - sale.points_paid)
    if not payable:
        if parts:
            raise PharmacyError(_("Nothing is left to pay."))
        return []
    if not parts:
        raise PharmacyError(_("Choose how they are paying."))
    cash = [part for part in parts if part["mode"].kind == PaymentKind.CASH]
    if len(cash) > 1:
        raise PharmacyError(_("Put all the cash in one line."))
    kept, other = [], Decimal(0)
    for part in parts:
        amount = money(part["amount"])
        if amount <= 0:
            raise PharmacyError(_("A payment is more than nought."))
        mode, reference = part["mode"], (part.get("reference") or "").strip()[:60]
        if mode.kind == PaymentKind.CASH:
            continue
        if mode.needs_reference and not reference:
            raise PharmacyError(_("%(mode)s needs a transaction number.") % {"mode": mode})
        if mode.kind == PaymentKind.CREDIT and sale.patient is None:
            raise PharmacyError(_("Only a registered patient can take medicines on account."))
        other += amount
        kept.append({"mode": mode, "amount": amount, "reference": reference})
    if other > payable:
        raise PharmacyError(_("Card and mobile payments come to more than the bill."))
    owed = money(payable - other)
    if owed:
        if not cash:
            raise PharmacyError(_("%(owed)s is still to pay.") % {"owed": owed})
        given = money(cash[0]["amount"])
        if given < owed:
            raise PharmacyError(_("They gave %(given)s and owe %(total)s.") % {"given": given, "total": owed})
        kept.insert(0, {"mode": cash[0]["mode"], "amount": owed, "reference": ""})
        sale.tendered = given
    elif cash:
        raise PharmacyError(_("Nothing is left for cash to pay."))
    biggest = max(kept, key=lambda part: part["amount"])
    sale.mode, sale.reference = biggest["mode"], next((p["reference"] for p in kept if p["reference"]), "")
    return kept


def _check_payment(sale, mode, reference, tendered):
    if not sale.total:
        return
    if mode is None:
        raise PharmacyError(_("Choose how they are paying."))
    if mode.needs_reference and not (reference or "").strip():
        raise PharmacyError(_("%(mode)s needs a transaction number.") % {"mode": mode})
    if mode.kind == PaymentKind.CREDIT and sale.patient is None:
        raise PharmacyError(_("Only a registered patient can take medicines on account."))
    sale.mode, sale.reference = mode, (reference or "").strip()[:60]
    if mode.kind == PaymentKind.CASH and tendered is not None:
        if money(tendered) < sale.total:
            raise PharmacyError(
                _("They gave %(given)s and owe %(total)s.") % {"given": money(tendered), "total": sale.total}
            )
        sale.tendered = money(tendered)


# -------------------------------------------------------------- taking things back


@transaction.atomic
def take_back(sale, lines, *, reason, mode=None, actor=None):
    """Refund part of a sale. `lines` is [(sale line, units, back on the shelf)].

    A discount given on the sale comes off the refund in the same proportion. For
    somebody in a bed, or who took it on account, the refund is a credit on their bill and
    not cash.
    """
    lines = [(line, units, shelf) for line, units, shelf in lines if units]
    if not lines:
        raise PharmacyError(_("Enter how many are coming back."))
    if not (reason or "").strip():
        raise PharmacyError(_("Say why it is coming back."))
    with tenant_context(sale.tenant):
        sale = (
            Sale.objects.select_for_update(of=("self",)).select_related("admission", "mode").get(pk=sale.pk)
        )
        if sale.admission_id:
            if sale.admission.is_bill_closed:
                raise PharmacyError(_("Their bill is closed. Ask billing to reopen it first."))
            mode = None
        elif sale.on_account:
            mode = None
        elif sale.due:
            pass  # the customer's account takes it first; only the rest needs a way back
        elif mode is None and sale.total:
            raise PharmacyError(_("Choose how the refund is paid."))
        elif mode is not None and mode.kind == PaymentKind.CREDIT:
            raise PharmacyError(_("They paid for it, so it goes back as money."))

        back = SaleReturn.objects.create(
            tenant=sale.tenant,
            number=DocumentSeries.take("pharmacy_return", tenant=sale.tenant, branch=sale.store.branch),
            sale=sale,
            reason=reason.strip()[:200],
            mode=mode,
            returned_by=actor,
        )
        share = sale.total / sale.subtotal if sale.subtotal else Decimal(0)
        refund = Decimal(0)
        for line, units, shelf in lines:
            if line.sale_id != sale.pk:
                raise PharmacyError(_("That line is from another sale."))
            if units > line.returnable:
                raise PharmacyError(
                    _("%(medicine)s: only %(left)d can come back.")
                    % {"medicine": line.medicine, "left": line.returnable}
                )
            if shelf and line.batch.is_expired:
                raise PharmacyError(
                    _("%(batch)s has expired and cannot be sold again.") % {"batch": line.batch}
                )
            amount = money(line.unit_price * units * share)
            SaleReturnLine.objects.create(
                tenant=sale.tenant,
                sale_return=back,
                line=line,
                quantity=units,
                amount=amount,
                restocked=shelf,
            )
            refund += amount
            if shelf:
                move(
                    sale.store,
                    line.batch,
                    units,
                    kind=MoveKind.SALE_RETURN,
                    reference=back.number,
                    note=reason,
                    actor=actor,
                )
        # Rounding each line can leave a paisa over. The last of it settles exactly.
        earlier = list(sale.returns.exclude(pk=back.pk))
        already = money(sum(r.refund + r.to_account + r.points_value for r in earlier))
        everything = all(not line.returnable for line in sale.lines.prefetch_related("returns"))
        value = sale.total - already if everything else min(money(refund), sale.total - already)
        if sale.customer_id:
            _back_to_customer(sale, back, value, earlier)
        back.refund = money(value - back.to_account - back.points_value)
        if back.refund and mode is None and not (sale.admission_id or sale.on_account):
            raise PharmacyError(_("Choose how the refund is paid."))
        back.mode = mode if back.refund else None
        back.save()
        if sale.on_account:
            _take_off_bill(back, actor)
        return back


def _back_to_customer(sale, back, value, earlier):
    """What comes back off a customer's sale: their account first, points as points."""
    customer = Customer.objects.select_for_update(of=("self",)).get(pk=sale.customer_id)
    if sale.due:
        back.to_account = min(value, money(sale.due - sum(r.to_account for r in earlier)))
    if sale.total:
        share = value / sale.total
        if sale.points_paid:
            back.points_value = min(money(sale.points_paid * share), value - back.to_account)
            back.points_given = int(sale.points_used * share)
        back.points_taken = min(int(sale.points_earned * share), customer.points + back.points_given)
    customer.points = customer.points + back.points_given - back.points_taken
    customer.save(update_fields=["points", "updated_at"])


def _take_off_bill(back, actor):
    """Not billed yet, and the return simply goes on the bill with the rest of the sale.
    On a bill that has been issued, only a credit note can take it off again."""
    from apps.billing import ledger
    from apps.billing.models import BillLine, BillStatus

    rows = {f"rx:{line.line_id}": line.amount for line in back.lines.all()}
    billed = list(
        BillLine.objects.standing()
        .filter(source_key__in=rows, bill__status=BillStatus.ISSUED)
        .select_related("bill")
    )
    if not billed:
        return
    off = {line.pk: min(rows[line.source_key], line.left_to_credit) for line in billed}
    if any(off.values()):
        ledger.credit(
            billed[0].bill, off, reason=str(_("Medicines returned, %(n)s") % {"n": back.number}), actor=actor
        )
    back.credited_to_bill = True
    back.save(update_fields=["credited_to_bill", "updated_at"])


# ------------------------------------------------------------------ prescriptions


def waiting_prescriptions():
    """Signed, recent and not yet dispensed, newest first."""
    return (
        Prescription.objects.filter(
            is_dispensed=False,
            written_at__gte=timezone.now() - timedelta(days=PRESCRIPTION_DAYS),
        )
        .exclude(consultation__status=ConsultationStatus.DRAFT)
        .select_related("patient", "doctor__user")
        .prefetch_related("items__medicine")
    )


_PER_DAY = re.compile(r"^\s*\d+(?:\s*\+\s*\d+)+\s*$")
_LENGTH = re.compile(r"(\d+)\s*(day|week|month)", re.IGNORECASE)


def units_needed(item):
    """How many tablets "1+0+1 for 7 days" comes to, or None when it cannot be told.

    Only for things counted one at a time. Nobody should work out bottles of syrup from
    a frequency.
    """
    if item.quantity:
        return item.quantity
    if item.medicine is None or item.medicine.dose_form not in (DoseForm.TABLET, DoseForm.CAPSULE):
        return None
    length = _LENGTH.search(item.duration or "")
    if not length or not _PER_DAY.match(item.frequency or ""):
        return None
    a_day = sum(int(n) for n in re.findall(r"\d+", item.frequency))
    days = int(length[1]) * {"day": 1, "week": 7, "month": 30}[length[2].lower()]
    return a_day * days or None


def given_so_far(item):
    return sum(line.returnable for line in item.dispensed.prefetch_related("returns"))


def prescription_lines(prescription, store):
    """Each line with what is left to give, what there is, and what could stand in."""
    rows = []
    for item in prescription.items.select_related("medicine"):
        needed, given = units_needed(item), given_so_far(item)
        medicine = item.medicine
        rows.append(
            {
                "item": item,
                "medicine": medicine,
                "needed": needed,
                "given": given,
                "left": max((needed or 0) - given, 0),
                "available": on_hand(store, medicine) if medicine else 0,
                "instead": same_medicine(medicine, store) if medicine else [],
                "allergies": allergy_conflicts(
                    prescription.patient, medicine=medicine, written_as=item.written_as
                ),
            }
        )
    return rows


def same_medicine(medicine, store):
    """Other brands of the same generic, strength and form with stock, cheapest name first."""
    if not medicine.generic_name:
        return []
    brands = (
        Medicine.objects.active()
        .filter(
            generic_name__iexact=medicine.generic_name,
            strength__iexact=medicine.strength,
            dose_form=medicine.dose_form,
        )
        .exclude(pk=medicine.pk)
    )
    found = [(brand, on_hand(store, brand)) for brand in brands]
    return [{"medicine": brand, "available": units} for brand, units in found if units]


def _mark_if_complete(prescription):
    """Done once every line has had all it asked for. A line nobody can count stays open."""
    for item in prescription.items.select_related("medicine"):
        needed = units_needed(item)
        given = given_so_far(item)
        if not given or (needed and given < needed):
            return
    close_prescription(prescription)


def close_prescription(prescription):
    """Nothing more will be dispensed against it."""
    prescription.is_dispensed = True
    prescription.dispensed_at = timezone.now()
    prescription.save(update_fields=["is_dispensed", "dispensed_at", "updated_at"])


# ------------------------------------------------------------------- the till


def till_row(medicine, store):
    """What the counter page needs to price a line: every usable batch, in selling order."""
    levels = (
        StockLevel.objects.usable()
        .filter(store=store, batch__medicine=medicine)
        .select_related("batch")
        .first_to_expire()
    )
    batches = [[str(level.batch.sale_price), level.quantity] for level in levels]
    return {
        "id": medicine.pk,
        "name": medicine.label,
        "generic": medicine.generic_name,
        "form": medicine.get_dose_form_display(),
        "controlled": medicine.is_controlled,
        "available": sum(units for _price, units in batches),
        "batches": batches,
    }
