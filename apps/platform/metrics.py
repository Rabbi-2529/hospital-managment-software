"""Numbers for the console's front page.

Every query that touches hospital-owned rows runs inside `bypass_tenant()`. That is the
whole reason this module lives in `apps.platform` and not in `apps.subscriptions`:
a tests/test_tenant_coverage.py guard fails the build if any other app reaches across
hospitals.
"""

from collections import OrderedDict
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Sum
from django.utils import timezone

from apps.core.tenancy import bypass_tenant
from apps.subscriptions.models import PlatformInvoice, PlatformPayment
from apps.subscriptions.states import AccessState, Lifecycle
from apps.tenants.models import Tenant


def _month_starts(months):
    """The first day of each of the last `months` months, oldest first."""
    today = timezone.localdate().replace(day=1)
    out = []
    cursor = today
    for _ in range(months):
        out.append(cursor)
        cursor = (cursor - timedelta(days=1)).replace(day=1)
    return list(reversed(out))


def state_counts():
    """How many hospitals are in each access state, in one query."""
    counts = {state.value: 0 for state in AccessState}
    for row in Tenant.objects.with_access_state().values("access_state_sql").annotate(n=Count("id")):
        counts[row["access_state_sql"]] = row["n"]
    return counts


def mrr():
    """Monthly recurring revenue: every paying hospital's plan, normalised to a month.

    Trials are excluded -- counting revenue nobody has agreed to pay yet is how a
    dashboard starts lying to you.
    """
    total = Decimal("0.00")
    for tenant in Tenant.objects.filter(lifecycle=Lifecycle.ACTIVE).select_related("plan"):
        if tenant.plan and tenant.access_state == AccessState.ACTIVE:
            total += tenant.plan.monthly_price
    return total.quantize(Decimal("0.01"))


def arr():
    return (mrr() * 12).quantize(Decimal("0.01"))


def churn(days=30):
    """Share of hospitals that stopped paying in the window.

    Denominator is the number that were live at the start, so a month with no customers
    reports 0 rather than dividing by zero.
    """
    since = timezone.now() - timedelta(days=days)
    lost = Tenant.objects.filter(lifecycle=Lifecycle.CANCELLED, updated_at__gte=since).count()
    started_with = Tenant.objects.filter(created_at__lt=since).exclude(lifecycle=Lifecycle.PENDING).count()
    if not started_with:
        return {"lost": lost, "base": 0, "percent": 0.0}
    return {"lost": lost, "base": started_with, "percent": round(lost * 100 / started_with, 1)}


def signups_by_month(months=6):
    """New hospitals per month, for the growth chart."""
    starts = _month_starts(months)
    buckets = OrderedDict((d.strftime("%b %Y"), 0) for d in starts)
    earliest = starts[0]
    for tenant in Tenant.objects.filter(created_at__date__gte=earliest).only("created_at"):
        key = timezone.localtime(tenant.created_at).strftime("%b %Y")
        if key in buckets:
            buckets[key] += 1
    return buckets


def revenue_by_month(months=6):
    """Money actually received per month -- payments, not invoices."""
    starts = _month_starts(months)
    buckets = OrderedDict((d.strftime("%b %Y"), Decimal("0.00")) for d in starts)
    with bypass_tenant():
        rows = PlatformPayment.all_objects.filter(paid_on__gte=starts[0]).values("paid_on", "amount")
        for row in rows:
            key = row["paid_on"].strftime("%b %Y")
            if key in buckets:
                buckets[key] += row["amount"]
    return buckets


def receivables():
    """What is invoiced, unpaid and past due."""
    from apps.subscriptions.models import InvoiceStatus

    today = timezone.localdate()
    with bypass_tenant():
        open_invoices = PlatformInvoice.all_objects.exclude(
            status__in=[InvoiceStatus.PAID, InvoiceStatus.VOID, InvoiceStatus.DRAFT]
        ).prefetch_related("payments")
        outstanding = Decimal("0.00")
        overdue = Decimal("0.00")
        count = 0
        for invoice in open_invoices:
            balance = invoice.balance
            if balance <= 0:
                continue
            count += 1
            outstanding += balance
            if invoice.due_on < today:
                overdue += balance
    return {"outstanding": outstanding, "overdue": overdue, "count": count}


def plan_spread():
    """Hospitals per plan, for the doughnut."""
    rows = (
        Tenant.objects.filter(plan__isnull=False).values("plan__name").annotate(n=Count("id")).order_by("-n")
    )
    return OrderedDict((row["plan__name"], row["n"]) for row in rows)


def collected_total():
    with bypass_tenant():
        return PlatformPayment.all_objects.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")


def dashboard_snapshot():
    counts = state_counts()
    return {
        "states": counts,
        "total_hospitals": sum(counts.values()),
        "working": counts[AccessState.TRIAL] + counts[AccessState.ACTIVE] + counts[AccessState.GRACE],
        "mrr": mrr(),
        "arr": arr(),
        "churn": churn(),
        "signups": signups_by_month(),
        "revenue": revenue_by_month(),
        "receivables": receivables(),
        "plans": plan_spread(),
        "collected": collected_total(),
    }
