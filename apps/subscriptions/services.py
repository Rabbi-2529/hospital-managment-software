"""Every change to a hospital's commercial state goes through here.

Two reasons for one entry point rather than letting views set fields:

* every change writes a `SubscriptionEvent`, so "why is this hospital suspended?" always
  has an answer;
* the tenant context is handled in one place. `SubscriptionEvent` and `PlatformInvoice`
  are tenant-owned, and the platform console calls these functions from inside
  scoping lifted, where nothing would be stamped automatically.
"""

from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from apps.core.tenancy import tenant_context

from .models import (
    EventKind,
    InvoiceStatus,
    PlatformInvoice,
    PlatformPayment,
    SubscriptionEvent,
)
from .states import Lifecycle


def log_event(tenant, kind, summary, detail="", actor=None):
    with tenant_context(tenant):
        return SubscriptionEvent.objects.create(
            tenant=tenant, kind=kind, summary=summary, detail=detail, actor=actor
        )


@transaction.atomic
def start_trial(tenant, plan=None, days=None, actor=None):
    """Put a hospital on a trial. Used by signup and by the platform console."""
    plan = plan or tenant.plan
    days = days if days is not None else (plan.trial_days if plan else 14)
    tenant.plan = plan
    tenant.lifecycle = Lifecycle.ACTIVE
    tenant.trial_ends_at = timezone.localdate() + timedelta(days=days)
    tenant.paid_until = None
    tenant.save(update_fields=["plan", "lifecycle", "trial_ends_at", "paid_until", "updated_at"])
    log_event(
        tenant,
        EventKind.TRIAL_STARTED,
        f"{days}-day trial on {plan.name if plan else 'no plan'}",
        actor=actor,
    )
    return tenant


@transaction.atomic
def change_plan(tenant, plan, actor=None, note=""):
    previous = tenant.plan
    tenant.plan = plan
    tenant.save(update_fields=["plan", "updated_at"])
    log_event(
        tenant,
        EventKind.PLAN_CHANGED,
        f"{previous.name if previous else 'No plan'} -> {plan.name}",
        detail=note,
        actor=actor,
    )
    return tenant


@transaction.atomic
def extend_access(tenant, *, days=None, until=None, actor=None, note=""):
    """Push `paid_until` forward.

    Extending from today rather than from the old date would quietly shorten a renewal
    paid early, so the clock starts from whichever is later.
    """
    today = timezone.localdate()
    if until is None:
        base = tenant.paid_until if tenant.paid_until and tenant.paid_until > today else today
        until = base + timedelta(days=days or 30)
    tenant.paid_until = until
    if tenant.lifecycle in {Lifecycle.PENDING, Lifecycle.CANCELLED}:
        tenant.lifecycle = Lifecycle.ACTIVE
    tenant.save(update_fields=["paid_until", "lifecycle", "updated_at"])
    log_event(tenant, EventKind.EXTENDED, f"Paid until {until:%d %b %Y}", detail=note, actor=actor)
    return tenant


@transaction.atomic
def suspend(tenant, reason, actor=None):
    tenant.lifecycle = Lifecycle.SUSPENDED
    tenant.suspended_reason = reason
    tenant.suspended_at = timezone.now()
    tenant.save(update_fields=["lifecycle", "suspended_reason", "suspended_at", "updated_at"])
    log_event(tenant, EventKind.SUSPENDED, reason or "Suspended", actor=actor)
    return tenant


@transaction.atomic
def reactivate(tenant, actor=None, note=""):
    tenant.lifecycle = Lifecycle.ACTIVE
    tenant.suspended_reason = ""
    tenant.suspended_at = None
    tenant.save(update_fields=["lifecycle", "suspended_reason", "suspended_at", "updated_at"])
    log_event(tenant, EventKind.REACTIVATED, "Reactivated", detail=note, actor=actor)
    return tenant


@transaction.atomic
def cancel(tenant, reason="", actor=None):
    tenant.lifecycle = Lifecycle.CANCELLED
    tenant.save(update_fields=["lifecycle", "updated_at"])
    log_event(tenant, EventKind.CANCELLED, reason or "Cancelled", actor=actor)
    return tenant


def set_feature_override(tenant, key, value, actor=None):
    """value True/False forces the module on or off; None hands it back to the plan."""
    overrides = dict(tenant.feature_overrides or {})
    if value is None:
        overrides.pop(key, None)
        word = "follows the plan"
    else:
        overrides[key] = bool(value)
        word = "on" if value else "off"
    tenant.feature_overrides = overrides
    tenant.save(update_fields=["feature_overrides", "updated_at"])
    log_event(tenant, EventKind.NOTE, f"Module '{key}' {word}", actor=actor)
    return tenant


# ------------------------------------------------------------------------- invoicing
def next_invoice_number(tenant):
    """Sequential per hospital, so numbering never reveals how many customers exist."""
    with tenant_context(tenant):
        last = PlatformInvoice.objects.filter(tenant=tenant).aggregate(n=Max("number"))["n"]
    if not last:
        return "INV-0001"
    try:
        return f"INV-{int(str(last).rsplit('-', 1)[-1]) + 1:04d}"
    except (ValueError, IndexError):
        return f"INV-{timezone.now():%Y%m%d%H%M%S}"


@transaction.atomic
def issue_invoice(
    tenant,
    *,
    plan=None,
    period_start=None,
    period_end=None,
    amount=None,
    discount=Decimal("0.00"),
    tax=Decimal("0.00"),
    due_in_days=7,
    actor=None,
    status=InvoiceStatus.SENT,
    note="",
):
    """Bill a hospital for one subscription period."""
    plan = plan or tenant.plan
    if plan is None:
        raise ValueError("Cannot invoice a hospital with no plan.")
    start = period_start or (tenant.paid_until or timezone.localdate())
    end = period_end or (start + timedelta(days=plan.period_days))

    with tenant_context(tenant):
        invoice = PlatformInvoice.objects.create(
            tenant=tenant,
            number=next_invoice_number(tenant),
            plan=plan,
            period_start=start,
            period_end=end,
            due_on=timezone.localdate() + timedelta(days=due_in_days),
            amount=amount if amount is not None else plan.price,
            discount=discount,
            tax=tax,
            currency=plan.currency,
            status=status,
            note=note,
        )
    log_event(tenant, EventKind.NOTE, f"Invoice {invoice.number} issued", actor=actor)
    return invoice


@transaction.atomic
def record_payment(invoice, *, amount, method, paid_on=None, reference="", note="", actor=None, extend=True):
    """Record money received, and move `paid_until` when the invoice is settled.

    Extending only once the invoice is fully settled keeps a part payment from buying a
    full period.
    """
    tenant = invoice.tenant
    with tenant_context(tenant):
        payment = PlatformPayment.objects.create(
            tenant=tenant,
            invoice=invoice,
            amount=amount,
            method=method,
            paid_on=paid_on or timezone.localdate(),
            reference=reference,
            note=note,
            recorded_by=actor,
        )
        invoice.refresh_from_db()
        invoice.recalculate_status()
        # `is_settled` reads the balance, which needs the tenant active -- so decide
        # inside the context, not after it.
        settled = invoice.is_settled

    if extend and settled:
        extend_access(
            tenant,
            until=invoice.period_end,
            actor=actor,
            note=f"Invoice {invoice.number} settled",
        )
    return payment


def refresh_overdue_invoices(tenant=None):
    """Mark sent invoices overdue once their due date passes. Safe to run daily."""
    today = timezone.localdate()
    changed = 0
    scope = PlatformInvoice.objects if tenant is None else PlatformInvoice.objects.filter(tenant=tenant)
    for invoice in scope.filter(status=InvoiceStatus.SENT, due_on__lt=today):
        invoice.status = InvoiceStatus.OVERDUE
        invoice.save(update_fields=["status", "updated_at"])
        changed += 1
    return changed
