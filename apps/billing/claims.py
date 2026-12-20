"""Insurers, the companies that administer for them, and employers who pay.

A claim splits a bill in two. The patient pays their share at the counter and goes home;
the rest is chased from here. Whatever the payer will not pay ends up in one of two
places, and somebody has to choose which: back with the patient, or written off.
"""

from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries, PaymentKind

from . import ledger
from .charges import BillingError
from .models import (
    Claim,
    ClaimEvent,
    ClaimStatus,
    Settlement,
    SettlementLine,
    WriteOff,
    money,
)


def _lock(claim):
    return Claim.objects.select_for_update(of=("self",)).get(pk=claim.pk)


def _log(claim, note="", actor=None):
    ClaimEvent.objects.create(
        tenant=claim.tenant, claim=claim, status=claim.status, note=(note or "").strip()[:250], by=actor
    )


# ------------------------------------------------------------------ eligibility


def used_so_far(policy, *, leaving_out=None):
    """What has already been claimed on this policy since it was last renewed."""
    rows = Claim.objects.live().filter(policy=policy, bill__isnull=False)
    if policy.valid_from:
        rows = rows.filter(created_at__date__gte=policy.valid_from)
    if leaving_out is not None:
        rows = rows.exclude(pk=leaving_out.pk)
    sums = rows.aggregate(claimed=Sum("claimed"), back=Sum("back_to_patient"), off=Sum("written_off"))
    return money(sums["claimed"]) - money(sums["back"]) - money(sums["off"])


def cover_for(policy, total, *, on=None, claim=None):
    """What this policy would pay of `total`, and every reason it is not more.

    The agreed amount caps it, then the limit left on the policy, after the share the
    patient always pays has come off.
    """
    notes, total = [], money(total)
    if policy.payer_id is None:
        return {
            "pays": money(0),
            "patient": total,
            "ok": False,
            "notes": [_("Say which company this policy is with.")],
        }
    if not policy.in_force_on(on or timezone.localdate()):
        return {"pays": money(0), "patient": total, "ok": False, "notes": [_("The policy is not in force.")]}
    pays = money(total * (100 - policy.copay_percent) / 100)
    if policy.copay_percent:
        notes.append(_("The patient pays %(n)s%%.") % {"n": f"{policy.copay_percent.normalize():f}"})
    if policy.coverage_limit is not None:
        left = max(money(policy.coverage_limit) - used_so_far(policy, leaving_out=claim), money(0))
        if pays > left:
            pays = left
            notes.append(_("Only %(left)s is left on the policy.") % {"left": left})
    agreed = claim.preauth_amount if claim is not None else None
    if agreed is not None and pays > agreed:
        pays = money(agreed)
        notes.append(_("They agreed to %(n)s beforehand.") % {"n": money(agreed)})
    if policy.payer.needs_preauth and agreed is None:
        notes.append(_("%(payer)s wants to agree to it first.") % {"payer": policy.payer})
    return {"pays": pays, "patient": money(total - pays), "ok": pays > 0, "notes": notes}


# ------------------------------------------------------------------ the claim


@transaction.atomic
def open_claim(policy, *, bill=None, admission=None, amount=None, actor=None):
    """Say somebody else is paying: for a draft bill, or for a stay that has just begun."""
    with tenant_context(policy.tenant):
        patient = bill.patient if bill is not None else admission.patient
        if policy.patient_id != patient.pk:
            raise BillingError(_("That policy belongs to somebody else."))
        day = timezone.localtime(admission.admitted_at).date() if admission else timezone.localdate()
        verdict = cover_for(policy, bill.total if bill else 0, on=day)
        if policy.payer_id is None or not policy.in_force_on(day):
            raise BillingError(verdict["notes"][0])
        if bill is not None:
            bill = ledger.lock_bill(bill)
            if not bill.is_draft:
                raise BillingError(_("The bill has been issued. Add the insurer before issuing it."))
            admission = admission or bill.admission
        rivals = Claim.objects.live().filter(bill=bill) if bill else admission.claims.live()
        if rivals.exists():
            raise BillingError(_("There is a claim on it already."))
        claim = Claim.objects.create(
            tenant=policy.tenant,
            number=DocumentSeries.take("claim", tenant=policy.tenant),
            patient=patient,
            policy=policy,
            payer=policy.payer,
            admission=admission,
            bill=bill,
            opened_by=actor,
        )
        _log(claim, actor=actor)
        if bill is not None:
            if amount is not None:
                return set_amount(claim, amount, actor=actor)
            ledger.refresh(bill)
        return _lock(claim)


def reprice(claim, bill):
    """Keep the claim in step with a draft bill. Called by `ledger.refresh`, not by hand."""
    if claim.claimed_by_hand:
        claim.claimed = min(claim.claimed, bill.total)
    else:
        day = timezone.localdate()
        if claim.admission_id:
            day = timezone.localtime(claim.admission.admitted_at).date()
        claim.claimed = cover_for(claim.policy, bill.total, on=day, claim=claim)["pays"]
    claim.save(update_fields=["claimed", "updated_at"])


@transaction.atomic
def set_amount(claim, amount, *, actor=None):
    """Their share is this much, whatever the percentages say."""
    with tenant_context(claim.tenant):
        claim = _lock(claim)
        if not claim.is_live or claim.submitted_on or claim.bill_id is None:
            raise BillingError(_("It is too late to change what is claimed."))
        bill = ledger.lock_bill(claim.bill)
        amount = money(amount)
        if amount <= 0 or amount > bill.net:
            raise BillingError(_("The bill is for %(total)s.") % {"total": bill.net})
        claim.claimed, claim.claimed_by_hand = amount, True
        claim.save(update_fields=["claimed", "claimed_by_hand", "updated_at"])
        _log(claim, _("Claiming %(n)s") % {"n": amount}, actor)
        ledger.refresh(bill)
        return _lock(claim)


@transaction.atomic
def ask_preauth(claim, *, amount, note="", actor=None):
    with tenant_context(claim.tenant):
        claim = _lock(claim)
        if claim.status not in (ClaimStatus.OPEN, ClaimStatus.PREAUTH, ClaimStatus.AUTHORISED):
            raise BillingError(_("It is too late for pre-authorisation."))
        if money(amount) <= 0:
            raise BillingError(_("Enter how much you are asking them to agree to."))
        claim.preauth_asked, claim.status = money(amount), ClaimStatus.PREAUTH
        claim.save()
        _log(claim, note or _("Asked for %(n)s") % {"n": claim.preauth_asked}, actor)
        return claim


@transaction.atomic
def preauth_answer(claim, *, agreed, reference="", until=None, note="", actor=None):
    """What they said. `agreed` of nought is a no."""
    with tenant_context(claim.tenant):
        claim = _lock(claim)
        if claim.status != ClaimStatus.PREAUTH:
            raise BillingError(_("They have not been asked."))
        agreed = money(agreed)
        if agreed > 0 and not (reference or "").strip():
            raise BillingError(_("Write their approval number. They will not pay without it."))
        if agreed <= 0:
            return _end(claim, ClaimStatus.REJECTED, note or _("Pre-authorisation refused"), actor)
        claim.preauth_amount, claim.preauth_ref = agreed, reference.strip()[:60]
        claim.preauth_until, claim.status = until, ClaimStatus.AUTHORISED
        claim.save()
        _log(claim, note or _("Agreed to %(n)s") % {"n": agreed}, actor)
        if claim.bill_id:
            ledger.refresh(ledger.lock_bill(claim.bill))
        return _lock(claim)


@transaction.atomic
def submit(claim, *, reference="", on=None, note="", actor=None):
    """Send it. From here their share is on the clock."""
    with tenant_context(claim.tenant):
        claim = _lock(claim)
        if claim.status not in (ClaimStatus.OPEN, ClaimStatus.AUTHORISED, ClaimStatus.QUERIED):
            raise BillingError(_("That cannot be sent now."))
        if claim.bill_id is None or not claim.bill.is_issued:
            raise BillingError(_("The bill has to be issued before the claim is sent."))
        if claim.claimed <= 0:
            raise BillingError(_("There is nothing to claim."))
        if claim.payer.needs_preauth and claim.preauth_amount is None:
            raise BillingError(_("%(payer)s wants to agree to it first.") % {"payer": claim.payer})
        if claim.submitted_on is None:
            claim.submitted_on = on or timezone.localdate()
        claim.claim_ref = (reference or "").strip()[:60] or claim.claim_ref
        claim.due_on = timezone.localdate() + timedelta(days=claim.payer.credit_days)
        claim.status = ClaimStatus.SUBMITTED
        claim.save()
        _log(claim, note, actor)
        return claim


@transaction.atomic
def query(claim, *, note, actor=None):
    """They want something more before they pay."""
    if not (note or "").strip():
        raise BillingError(_("Write what they asked for."))
    with tenant_context(claim.tenant):
        claim = _lock(claim)
        if claim.status != ClaimStatus.SUBMITTED:
            raise BillingError(_("That claim has not been sent, or is finished."))
        claim.status = ClaimStatus.QUERIED
        claim.save(update_fields=["status", "updated_at"])
        _log(claim, note, actor)
        return claim


@transaction.atomic
def reject(claim, *, note, actor=None):
    """They will pay none of it. The patient owes the whole bill again."""
    if not (note or "").strip():
        raise BillingError(_("Write why they refused."))
    with tenant_context(claim.tenant):
        claim = _lock(claim)
        if claim.status not in (ClaimStatus.SUBMITTED, ClaimStatus.QUERIED):
            raise BillingError(_("That claim has not been sent, or is finished."))
        if claim.settled:
            raise BillingError(_("They have paid some of it. Say what happens to the rest instead."))
        return _end(claim, ClaimStatus.REJECTED, note, actor)


@transaction.atomic
def withdraw(claim, *, note="", actor=None):
    with tenant_context(claim.tenant):
        claim = _lock(claim)
        if not claim.is_live or claim.submitted_on:
            raise BillingError(_("It has been sent already."))
        return _end(claim, ClaimStatus.CANCELLED, note, actor)


def _end(claim, status, note, actor):
    claim.status = status
    claim.save(update_fields=["status", "updated_at"])
    _log(claim, note, actor)
    if claim.bill_id:
        ledger.refresh(ledger.lock_bill(claim.bill))
    return _lock(claim)


# ------------------------------------------------------------------ being paid


@transaction.atomic
def settle(payer, amounts, *, mode, reference="", received_on=None, note="", actor=None):
    """One payment from a payer, shared out over the claims it is for.

    `amounts` is {claim pk: amount}. A cheque that covers thirty claims is entered once,
    with the amounts from the list that came with it.
    """
    amounts = {pk: money(amount) for pk, amount in amounts.items() if amount}
    if not amounts:
        raise BillingError(_("Enter what they paid on at least one claim."))
    if mode is None or mode.kind == PaymentKind.CREDIT:
        raise BillingError(_("Choose how they paid."))
    if mode.needs_reference and not (reference or "").strip():
        raise BillingError(_("%(mode)s needs a transaction number.") % {"mode": mode})
    received_on = received_on or timezone.localdate()
    if received_on > timezone.localdate():
        raise BillingError(_("That date has not come yet."))
    with tenant_context(payer.tenant):
        row = Settlement.objects.create(
            tenant=payer.tenant,
            number=DocumentSeries.take("settlement", tenant=payer.tenant),
            payer=payer,
            amount=sum(amounts.values(), Decimal(0)),
            mode=mode,
            reference=(reference or "").strip()[:60],
            received_on=received_on,
            note=(note or "").strip()[:200],
            entered_by=actor,
        )
        claims = {
            c.pk: c for c in Claim.objects.select_for_update(of=("self",)).filter(payer=payer, pk__in=amounts)
        }
        for pk, amount in amounts.items():
            claim = claims.get(pk)
            if claim is None or claim.status not in (ClaimStatus.SUBMITTED, ClaimStatus.QUERIED):
                raise BillingError(
                    _("One of those claims is not waiting to be paid by %(payer)s.") % {"payer": payer}
                )
            if amount < 0 or amount > claim.balance:
                raise BillingError(
                    _("%(claim)s: they owe %(left)s on that.") % {"claim": claim, "left": claim.balance}
                )
            SettlementLine.objects.create(tenant=payer.tenant, settlement=row, claim=claim, amount=amount)
            claim.settled = money(claim.settled + amount)
            _close_if_done(claim)
            claim.save()
            _log(claim, _("Paid %(n)s, %(number)s") % {"n": amount, "number": row.number}, actor)
            ledger.refresh(ledger.lock_bill(claim.bill))
        return row


def _close_if_done(claim):
    if claim.balance <= 0:
        claim.status = ClaimStatus.SETTLED


@transaction.atomic
def shortfall(claim, *, to_patient=0, written_off=0, note="", actor=None):
    """They have paid what they are going to. Decide who carries the rest."""
    to_patient, off = money(to_patient), money(written_off)
    if not (note or "").strip():
        raise BillingError(_("Write why they paid less."))
    with tenant_context(claim.tenant):
        claim = _lock(claim)
        if claim.status not in (ClaimStatus.SUBMITTED, ClaimStatus.QUERIED):
            raise BillingError(_("That claim has not been sent, or is finished."))
        if to_patient < 0 or off < 0 or not to_patient + off:
            raise BillingError(_("Enter how much."))
        if to_patient + off > claim.balance:
            raise BillingError(_("Only %(left)s is still owed.") % {"left": claim.balance})
        if off and not (actor and actor.has_perm("billing.writeoff_bill")):
            raise BillingError(_("You cannot write money off. Ask somebody who can."))
        if off:
            WriteOff.objects.create(
                tenant=claim.tenant,
                bill=claim.bill,
                claim=claim,
                amount=off,
                reason=note.strip()[:200],
                written_by=actor,
            )
        claim.back_to_patient = money(claim.back_to_patient + to_patient)
        claim.written_off = money(claim.written_off + off)
        _close_if_done(claim)
        claim.save()
        _log(claim, note, actor)
        ledger.refresh(ledger.lock_bill(claim.bill))
        return _lock(claim)
