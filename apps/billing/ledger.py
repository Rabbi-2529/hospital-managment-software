"""Making up a bill, issuing it, and taking things off it afterwards.

A bill is worked out in one order, every time:

    charge  -  what a package covers  -  discount  +  tax  =  amount

and then, for the whole bill:

    total - credit notes - the insurer's part - written off - paid  =  owed by the patient

`work_out` does the first for a draft. `refresh` does the second for any bill, from the
rows underneath and never from the figure it wrote last time.
"""

from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.events import announce
from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries

from . import charges, commission
from .charges import BillingError
from .models import (
    Bill,
    BillKind,
    BillLine,
    BillStatus,
    CreditNote,
    CreditNoteLine,
    DiscountState,
    LineKind,
    Package,
    RefundStatus,
    WaivedCharge,
    WriteOff,
    money,
)

#: Inpatient charge kinds carry the same names here.
SHARED_KEYS = ("lab:", "img:", "ot:", "otitem:", "rx:", "rxback:")


def lock_bill(bill):
    return Bill.objects.select_for_update(of=("self",)).get(pk=bill.pk)


def _require_draft(bill):
    if not bill.is_draft:
        raise BillingError(_("%(bill)s has been issued. Use a credit note to change it.") % {"bill": bill})


# ----------------------------------------------------------- putting lines on it


@transaction.atomic
def open_bill(patient, *, branch, actor=None):
    """A draft for this patient: the one already started, if there is one."""
    with tenant_context(patient.tenant):
        started = Bill.objects.filter(
            patient=patient, kind=BillKind.OPD, status=BillStatus.DRAFT, branch=branch
        ).first()
        return started or Bill.objects.create(
            tenant=patient.tenant, patient=patient, branch=branch, created_by=actor
        )


def _add(bill, *, kind, description, unit_price, quantity=1, charged_on=None, actor=None, **rest):
    service = rest.get("service")
    tax = service.tax if service is not None and service.is_taxable else None
    if tax is not None and tax.is_active:
        rest.update(tax_name=tax.name, tax_rate=tax.rate, tax_inclusive=tax.is_inclusive)
    return BillLine.objects.create(
        tenant=bill.tenant,
        bill=bill,
        kind=kind,
        description=str(description)[:200],
        unit_price=unit_price,
        quantity=quantity,
        charged_on=charged_on or timezone.localdate(),
        allow_discount=service.allow_discount if service is not None else True,
        added_by=actor,
        **rest,
    )


@transaction.atomic
def add_charges(bill, keys, *, actor=None):
    """Put charges the departments made on a draft. `keys` says which of them."""
    with tenant_context(bill.tenant):
        bill = lock_bill(bill)
        _require_draft(bill)
        ready = {charge.key: charge for charge in charges.unbilled_for(bill.patient)}
        groups = {ready[key].group for key in keys if key in ready} - {""}
        chosen = [row for row in ready.values() if row.key in keys or row.group in groups]
        if not chosen:
            raise BillingError(_("Those are already on a bill, or were called off."))
        for charge in chosen:
            _add_charge(bill, charge, actor)
        return work_out(bill)


def _add_charge(bill, charge, actor):
    _add(
        bill,
        kind=charge.kind,
        description=charge.description,
        unit_price=charge.unit_price,
        quantity=charge.quantity,
        charged_on=charge.charged_on,
        service=charge.service,
        doctor=charge.doctor,
        referrer=charge.referrer,
        source_key=charge.key,
        actor=actor,
    )


@transaction.atomic
def add_service(bill, *, service, quantity=1, doctor=None, note="", actor=None):
    """Something from the price list. A package is one of these, and covers the rest."""
    with tenant_context(bill.tenant):
        bill = lock_bill(bill)
        _require_draft(bill)
        package = Package.objects.filter(service=service, is_active=True).first()
        if package is not None and quantity != 1:
            raise BillingError(_("Add a package once."))
        if package is not None and bill.lines.filter(kind=LineKind.PACKAGE, service=service).exists():
            raise BillingError(_("%(service)s is already on this bill.") % {"service": service})
        note = (note or "").strip()
        _add(
            bill,
            kind=LineKind.PACKAGE if package else LineKind.SERVICE,
            description=f"{service.name}, {note}" if note else service.name,
            unit_price=service.price_for(branch=bill.branch),
            quantity=quantity,
            service=service,
            doctor=doctor,
            actor=actor,
        )
        return work_out(bill)


def from_the_ward(bill):
    """The lines that belong to the ward's own bill, and can only be struck out there."""
    if bill.kind != BillKind.IPD:
        return set()
    posted = set(bill.admission.charges.exclude(source_key="").values_list("source_key", flat=True))
    return {
        line.pk
        for line in bill.lines.all()
        if line.source_key.startswith("stay:") or line.source_key in posted
    }


@transaction.atomic
def remove_line(line, *, actor=None):
    """Take a line off a draft. If a department made the charge, it is unbilled again."""
    with tenant_context(line.tenant):
        bill = lock_bill(line.bill)
        _require_draft(bill)
        if line.pk in from_the_ward(bill):
            raise BillingError(
                _("That comes from the ward's bill. Reopen the bill there and strike it out with a reason.")
            )
        line.delete()
        return work_out(bill)


@transaction.atomic
def waive(patient, key, *, reason, actor=None):
    """Not charging for it. Written down, because an unbilled test is also how money leaks."""
    if not (reason or "").strip():
        raise BillingError(_("Say why it is not being charged for."))
    with tenant_context(patient.tenant):
        charge = next((c for c in charges.unbilled_for(patient) if c.key == key), None)
        if charge is None:
            raise BillingError(_("That is already on a bill, or was called off."))
        return WaivedCharge.objects.create(
            tenant=patient.tenant,
            patient=patient,
            source_key=key,
            description=charge.description[:200],
            amount=charge.amount,
            reason=reason.strip()[:200],
            waived_by=actor,
        )


# ------------------------------------------------------------------ the figures


def work_out(bill):
    """Price a draft from its lines, then bring the totals up to date."""
    lines = list(bill.lines.standing().order_by("pk"))
    for line in lines:
        line.gross = money(line.unit_price * line.quantity)
        line.covered, line.package = money(0), None
    _cover(lines)
    _spread_discount(bill, lines)
    for line in lines:
        _tax(line)
        line.save()
    bill.gross = money(sum(line.gross for line in lines))
    bill.covered = money(sum(line.covered for line in lines))
    bill.discount = money(sum(line.discount for line in lines))
    bill.tax = money(sum(line.tax for line in lines))
    bill.total = money(sum(line.amount for line in lines))
    bill.save()
    return refresh(bill)


def _cover(lines):
    """Take whatever a package includes off the lines it includes.

    Things given come before things returned, so that returning half of what a package
    allowed gives back half the allowance and not money.
    """
    packages = {
        package.service_id: package
        for package in Package.objects.filter(
            service__in=[line.service_id for line in lines if line.kind == LineKind.PACKAGE]
        ).prefetch_related("items")
    }
    for parent in [line for line in lines if line.kind == LineKind.PACKAGE]:
        package = packages.get(parent.service_id)
        for item in package.items.all() if package else ():
            units, worth = item.max_quantity, item.max_amount
            used = Decimal(0)
            open_lines = [
                line
                for line in lines
                if line.kind != LineKind.PACKAGE and line.package is None and item.matches(line)
            ]
            for line in sorted(open_lines, key=lambda row: row.unit_price < 0):
                if line.unit_price < 0:
                    cover = max(line.gross, -used)
                else:
                    count = line.quantity if units is None else min(units, line.quantity)
                    cover = line.unit_price * count
                    if worth is not None:
                        cover = min(cover, worth - used)
                    if units is not None:
                        units -= count
                if not cover:
                    continue
                line.covered, line.package = money(cover), parent
                used += cover


def discountable(bill):
    """What a discount is worked out on: not packages' contents, not protected services."""
    lines = bill.lines.standing().filter(allow_discount=True)
    return money(sum(line.gross - line.covered for line in lines))


def _spread_discount(bill, lines):
    """Share the discount over the lines, so each line's tax and commission are right."""
    for line in lines:
        line.discount = money(0)
    if bill.discount_state != DiscountState.GIVEN:
        return
    shared = [line for line in lines if line.allow_discount]
    base = sum(line.gross - line.covered for line in shared)
    if base <= 0:
        return
    if bill.discount_percent is not None:
        wanted = money(base * bill.discount_percent / 100)
    else:
        wanted = min(money(bill.discount_asked), money(base))
    left = wanted
    for line in shared[:-1]:
        line.discount = money(wanted * (line.gross - line.covered) / base)
        left -= line.discount
    # The last line takes the odd paisa, so the parts add up to what was promised.
    shared[-1].discount = money(left)


def _tax(line):
    value = line.gross - line.covered - line.discount
    if not line.tax_rate:
        line.tax, line.amount = money(0), money(value)
    elif line.tax_inclusive:
        line.amount = money(value)
        line.tax = money(value - value / (1 + line.tax_rate / 100))
    else:
        line.tax = money(value * line.tax_rate / 100)
        line.amount = money(value + line.tax)


def _total(queryset, field="amount"):
    # Quantized because SQLite adds decimals up as floats.
    return money(queryset.aggregate(n=Sum(field))["n"])


def refresh(bill):
    """Bring the stored totals into line with the receipts, claims and notes."""
    from . import claims

    live = bill.claims.live().first()
    if live is not None and bill.is_draft:
        claims.reprice(live, bill)
    bill.credited = _total(bill.credit_notes.all())
    bill.payer_share = live.share if live else money(0)
    bill.payer_due = live.balance if live else money(0)
    bill.written_off = _total(bill.write_offs.filter(claim__isnull=True))
    received = _total(bill.receipts.standing())
    used = _total(bill.deposit_uses.filter(undone_at__isnull=True))
    back = _total(bill.refunds.filter(status=RefundStatus.PAID))
    bill.paid = money(received + used - back)
    if bill.status == BillStatus.CANCELLED:
        bill.due = money(-bill.paid)
        bill.payer_share = bill.payer_due = money(0)
    else:
        bill.due = money(bill.total - bill.credited - bill.payer_share - bill.written_off - bill.paid)
    bill.save()
    _let_them_go(bill)
    return bill


def _let_them_go(bill):
    """An inpatient who has paid has no more to do with accounts."""
    if bill.kind != BillKind.IPD or not bill.is_issued or bill.due > 0:
        return
    admission = bill.admission
    admission.refresh_from_db()
    if admission.is_bill_closed and not admission.bill_cleared_at:
        last = bill.receipts.standing().first()
        admission.bill_cleared_at = timezone.now()
        admission.bill_cleared_by = last.taken_by if last else bill.issued_by
        admission.bill_note = str(
            _("Paid, %(number)s") % {"number": last.number} if last else _("Nothing left to pay")
        )
        admission.save(update_fields=["bill_cleared_at", "bill_cleared_by", "bill_note", "updated_at"])


# ------------------------------------------------------------------- discounts


@transaction.atomic
def ask_discount(bill, *, reason, percent=None, amount=None, note="", actor=None):
    """Give a discount, or ask for one that somebody else has to agree to."""
    with tenant_context(bill.tenant):
        bill = lock_bill(bill)
        _require_draft(bill)
        if (percent is None) == (amount is None):
            raise BillingError(_("Enter a percentage or an amount, one of them."))
        if reason is None:
            raise BillingError(_("Say why there is a discount."))
        base = discountable(bill)
        asked = money(base * percent / 100) if percent is not None else money(amount)
        if asked <= 0:
            raise BillingError(_("Enter how much the discount is."))
        if asked > money(base * reason.max_percent / 100):
            raise BillingError(
                _("%(reason)s allows up to %(percent)s%% of %(base)s.")
                % {"reason": reason, "percent": f"{reason.max_percent.normalize():f}", "base": base}
            )
        may_approve = actor is not None and actor.has_perm("billing.approve_bill")
        agreed = may_approve or not reason.needs_approval
        bill.discount_percent, bill.discount_asked = percent, asked
        bill.discount_reason, bill.discount_note = reason, (note or "").strip()[:200]
        bill.discount_by = actor
        bill.discount_state = DiscountState.GIVEN if agreed else DiscountState.WAITING
        bill.discount_approved_by = actor if agreed and reason.needs_approval else None
        bill.save()
        if not agreed:
            announce("discount_asked", bill, actor=actor)
        return work_out(bill)


@transaction.atomic
def decide_discount(bill, *, approve, actor=None):
    with tenant_context(bill.tenant):
        bill = lock_bill(bill)
        if not bill.is_draft or bill.discount_state != DiscountState.WAITING:
            raise BillingError(_("There is no discount waiting on that bill."))
        if approve:
            bill.discount_state = DiscountState.GIVEN
            bill.discount_approved_by = actor
            bill.save()
            return work_out(bill)
        return _drop_discount(bill)


@transaction.atomic
def drop_discount(bill):
    with tenant_context(bill.tenant):
        bill = lock_bill(bill)
        _require_draft(bill)
        return _drop_discount(bill)


def _drop_discount(bill):
    bill.discount_state, bill.discount_percent = DiscountState.NONE, None
    bill.discount_asked, bill.discount_note = money(0), ""
    bill.discount_reason = bill.discount_by = bill.discount_approved_by = None
    bill.save()
    return work_out(bill)


# ------------------------------------------------------------ issuing, cancelling


@transaction.atomic
def issue(bill, *, actor=None):
    """Close it to changes and give it its number. From here it is owed."""
    from . import cash

    with tenant_context(bill.tenant):
        bill = lock_bill(bill)
        if bill.is_issued:
            return bill
        _require_draft(bill)
        if not bill.lines.standing().exists():
            raise BillingError(_("There is nothing on this bill."))
        if bill.discount_state == DiscountState.WAITING:
            raise BillingError(_("The discount has not been approved yet."))
        if bill.kind == BillKind.IPD and not bill.admission.is_bill_closed:
            raise BillingError(_("The ward's bill is open. Close it there first."))
        bill = work_out(bill)
        if bill.total < 0:
            raise BillingError(_("This comes to less than nothing. Add what is being credited against."))
        if not bill.number:
            bill.number = DocumentSeries.take("opd_bill", tenant=bill.tenant, branch=bill.branch)
        bill.status = BillStatus.ISSUED
        bill.issued_at, bill.issued_by = timezone.now(), actor
        bill.save()
        commission.earn(bill)
        if bill.kind == BillKind.IPD:
            cash.use_deposits(bill, only_for_stay=True, actor=actor)
        bill = refresh(lock_bill(bill))
        announce("bill_issued", bill)
        return bill


@transaction.atomic
def discard_draft(bill):
    """A draft nobody wants. What was on it goes back to being unbilled."""
    with tenant_context(bill.tenant):
        bill = lock_bill(bill)
        _require_draft(bill)
        if bill.kind == BillKind.IPD:
            raise BillingError(_("This is the bill for a stay. Reopen it from the ward file instead."))
        if bill.claims.exists():
            raise BillingError(_("There is a claim on it. Withdraw that first."))
        bill.delete()


@transaction.atomic
def cancel(bill, *, reason, actor=None):
    """The whole bill was wrong. Its charges can be billed again; its number cannot."""
    if not (reason or "").strip():
        raise BillingError(_("Say why it is being cancelled."))
    with tenant_context(bill.tenant):
        bill = lock_bill(bill)
        if not bill.is_issued:
            raise BillingError(_("Only an issued bill is cancelled."))
        if bill.kind == BillKind.IPD:
            raise BillingError(_("This is the bill for a stay. Reopen it from the ward file instead."))
        if bill.receipts.standing().exists() or bill.refunds.exists():
            raise BillingError(_("Money has been taken on it. Write a credit note and refund them."))
        if bill.claims.live().exists():
            raise BillingError(_("There is a claim on it. Withdraw that first."))
        bill.deposit_uses.filter(undone_at__isnull=True).update(undone_at=timezone.now())
        commission.take_back(bill)
        bill.lines.update(is_standing=False)
        bill.status = BillStatus.CANCELLED
        bill.cancelled_at, bill.cancelled_by = timezone.now(), actor
        bill.cancel_reason = reason.strip()[:200]
        bill.save()
        return refresh(bill)


# ------------------------------------------------------------- after it is issued


@transaction.atomic
def credit(bill, amounts, *, reason, actor=None):
    """Take something off an issued bill. `amounts` is {line pk: amount}.

    If that leaves them having paid too much, the difference can be refunded. It is not
    handed back by itself: somebody has to ask for it and somebody has to agree.
    """
    amounts = {pk: money(amount) for pk, amount in amounts.items() if amount}
    if not amounts:
        raise BillingError(_("Enter how much is coming off."))
    if not (reason or "").strip():
        raise BillingError(_("Say why it is coming off."))
    with tenant_context(bill.tenant):
        bill = lock_bill(bill)
        if not bill.is_issued:
            raise BillingError(_("Only an issued bill takes a credit note."))
        note = CreditNote.objects.create(
            tenant=bill.tenant,
            number=DocumentSeries.take("credit_note", tenant=bill.tenant, branch=bill.branch),
            bill=bill,
            reason=reason.strip()[:200],
            written_by=actor,
        )
        for line in bill.lines.standing().filter(pk__in=amounts):
            amount = amounts.pop(line.pk)
            if amount < 0 or amount > line.left_to_credit:
                raise BillingError(
                    _("%(line)s: no more than %(left)s can come off.")
                    % {"line": line.description, "left": line.left_to_credit}
                )
            CreditNoteLine.objects.create(tenant=bill.tenant, note=note, line=line, amount=amount)
            line.credited = money(line.credited + amount)
            line.save(update_fields=["credited", "updated_at"])
            commission.take_back_part(line, amount)
            note.amount += amount
        if amounts:
            raise BillingError(_("One of those lines is not on this bill."))
        note.save(update_fields=["amount", "updated_at"])
        bill.refresh_from_db()
        live = bill.claims.live().first()
        if live is not None and live.share > money(bill.total - bill.credited - note.amount):
            raise BillingError(
                _("The claim on this bill is for more than would be left. Change the claim first.")
            )
        refresh(bill)
        return note


@transaction.atomic
def write_off(bill, *, amount, reason, actor=None):
    """Give up on what the patient owes, or on part of it."""
    if not (reason or "").strip():
        raise BillingError(_("Say why nobody will pay it."))
    with tenant_context(bill.tenant):
        bill = lock_bill(bill)
        amount = money(amount)
        if not bill.is_issued or amount <= 0 or amount > bill.due:
            raise BillingError(_("They owe %(due)s. You cannot write off more.") % {"due": max(bill.due, 0)})
        row = WriteOff.objects.create(
            tenant=bill.tenant, bill=bill, amount=amount, reason=reason.strip()[:200], written_by=actor
        )
        refresh(bill)
        return row


# ----------------------------------------------------------------- inpatient bills


def stay_bill(admission):
    return admission.bills.exclude(status=BillStatus.CANCELLED).filter(kind=BillKind.IPD).first()


@transaction.atomic
def bill_for_stay(admission, *, actor=None):
    """The ward has closed its bill. Copy the charges across, ready to settle.

    A reopened stay comes back through here: same bill, same number, the lines made
    again from what the ward now says.
    """
    with tenant_context(admission.tenant):
        bill = stay_bill(admission)
        if bill is None:
            bill = Bill.objects.create(
                tenant=admission.tenant,
                patient=admission.patient,
                branch=admission.branch,
                admission=admission,
                kind=BillKind.IPD,
                number=admission.bill_number,
                created_by=actor,
            )
        bill = lock_bill(bill)
        _require_draft(bill)
        rows = admission.charges.standing().select_related("service__tax", "doctor", "referrer")
        keys = {row.pk: _key_for(row) for row in rows}
        taken = set(
            BillLine.objects.standing()
            .filter(source_key__in=keys.values())
            .values_list("source_key", flat=True)
        )
        for row in rows:
            if keys[row.pk] in taken:
                continue
            _add(
                bill,
                kind=row.kind,
                description=row.description,
                unit_price=row.unit_price,
                quantity=row.quantity,
                charged_on=row.charged_on,
                service=row.service,
                doctor=row.doctor,
                referrer=row.referrer,
                source_key=keys[row.pk],
                actor=actor,
            )
        # They came in through emergency, so that is part of this stay.
        visit = getattr(admission, "emergency_visit", None)
        for charge in charges.unbilled_for(admission.patient):
            if visit is not None and charge.key == f"er:{visit.pk}":
                _add_charge(bill, charge, actor)
        for claim in admission.claims.live().filter(bill__isnull=True)[:1]:
            claim.bill = bill
            claim.save(update_fields=["bill", "updated_at"])
        return work_out(bill)


def _key_for(row):
    if row.source_key.startswith(SHARED_KEYS):
        return row.source_key
    return f"stay:{row.pk}"


@transaction.atomic
def reopen_stay(admission):
    """The ward is changing its charges. Payments stay; the lines are made again."""
    with tenant_context(admission.tenant):
        bill = stay_bill(admission)
        if bill is None:
            return None
        bill = lock_bill(bill)
        if bill.credit_notes.exists():
            raise BillingError(_("A credit note has been written on it, so it cannot be reopened."))
        if bill.claims.exclude(submitted_on=None).exists():
            raise BillingError(_("The claim has already been sent, so it cannot be reopened."))
        if bill.write_offs.exists():
            raise BillingError(_("Some of it has been written off, so it cannot be reopened."))
        if bill.commission.filter(payout__isnull=False).exists():
            raise BillingError(_("A doctor has been paid commission on it, so it cannot be reopened."))
        commission.take_back(bill)
        own = {_key_for(row) for row in admission.charges.all()}
        bill.lines.filter(source_key__in=own).delete()
        bill.status, bill.issued_at, bill.issued_by = BillStatus.DRAFT, None, None
        bill.save()
        return work_out(bill)
