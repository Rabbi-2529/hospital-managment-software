"""Things the hospital owns: what they are worth, who looks after them, where they went."""

from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries

from .models import (
    ENDING_SOON_DAYS,
    Asset,
    AssetCategory,
    AssetMove,
    AssetStatus,
    Depreciation,
    JobKind,
    MaintenanceJob,
    ServiceContract,
    money,
)
from .stock import InventoryError

DEFAULT_CATEGORIES = (
    # name, code, years, service every n months
    ("Medical equipment", "MED", 8, 6),
    ("Beds and furniture", "FURN", 10, 0),
    ("Computers", "IT", 4, 0),
    ("Vehicles", "VEH", 8, 3),
    ("Generators and lifts", "PLANT", 15, 3),
)


def ensure_default_asset_categories(tenant):
    with tenant_context(tenant):
        if AssetCategory.objects.exists():
            return False
        for name, code, years, service in DEFAULT_CATEGORIES:
            AssetCategory.objects.create(
                tenant=tenant, name=name, code=code, life_years=years, service_every_months=service
            )
        return True


# ------------------------------------------------------------------------ value


def months_between(start, end):
    """Whole months from one date to another."""
    months = (end.year - start.year) * 12 + end.month - start.month
    # The 31st has no anniversary in April, so the last day of the month completes it.
    if end.day < min(start.day, monthrange(end.year, end.month)[1]):
        months -= 1
    return max(months, 0)


def add_months(day, months):
    years, month = divmod(day.month - 1 + months, 12)
    year, month = day.year + years, month + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def value_on(asset, day=None):
    """What the books say it is worth on `day`.

    Worked out from the purchase each time and never stored, so correcting a wrong
    purchase date puts every figure right at once.
    """
    day = day or timezone.localdate()
    if asset.gone_on and day > asset.gone_on:
        return money(0)
    if day < asset.bought_on or asset.method == Depreciation.NONE:
        return money(asset.cost)
    months = months_between(asset.bought_on, day)
    cost, floor = Decimal(asset.cost), min(Decimal(asset.salvage), Decimal(asset.cost))
    if asset.method == Depreciation.STRAIGHT:
        life = asset.life_years * 12
        return money(cost - (cost - floor) * min(months, life) / life)
    years, part = divmod(months, 12)
    share = Decimal(asset.rate) / 100
    value = cost * (1 - share) ** years
    value -= value * share * part / 12
    return money(max(value, floor))


def schedule(asset):
    """One row a year: worth at the start, lost in the year, worth at the end."""
    if asset.method == Depreciation.NONE or not asset.cost:
        return []
    rows, value = [], money(asset.cost)
    for year in range(1, asset.life_years + 1):
        ends = add_months(asset.bought_on, 12 * year)
        last = bool(asset.gone_on and asset.gone_on < ends)
        left = value_on(asset, asset.gone_on if last else ends)
        rows.append(
            {
                "year": year,
                "ends": asset.gone_on if last else ends,
                "opening": value,
                "lost": value - left,
                "closing": left,
            }
        )
        value = left
        if last:
            break
    return rows


# --------------------------------------------------------------------- register


def check_asset(asset):
    if asset.salvage > asset.cost:
        raise InventoryError({"salvage": _("It cannot be worth more at the end than it cost.")})
    if asset.department_id and asset.department.branch_id != asset.branch_id:
        raise InventoryError({"department": _("That department is at another branch.")})


@transaction.atomic
def register_asset(asset, *, actor=None):
    """Give a new asset its tag and its first place."""
    with tenant_context(asset.tenant):
        check_asset(asset)
        if not asset.number:
            asset.number = DocumentSeries.take("asset", tenant=asset.tenant, branch=asset.branch)
        every = asset.category.service_every_months
        if asset.service_due_on is None and every:
            # An old machine going on the register now is due now, not in 2019.
            asset.service_due_on = max(add_months(asset.bought_on, every), timezone.localdate())
        asset.added_by = actor
        asset.save()
        AssetMove.objects.create(
            tenant=asset.tenant,
            asset=asset,
            department=asset.department,
            place=asset.place,
            note=str(_("Put on the register")),
            moved_by=actor,
        )
        return asset


def _held(asset):
    asset = Asset.objects.select_for_update(of=("self",)).get(pk=asset.pk)
    if asset.status == AssetStatus.GONE:
        raise InventoryError(_("That has been disposed of."))
    return asset


@transaction.atomic
def move_asset(asset, *, department=None, place="", note="", actor=None):
    with tenant_context(asset.tenant):
        asset = _held(asset)
        place = (place or "").strip()[:80]
        if department is None and not place:
            raise InventoryError(_("Say where it is going."))
        if department == asset.department and place == asset.place:
            raise InventoryError(_("It is already there."))
        asset.department, asset.place = department, place
        if department is not None:
            # Sending it to another site is a move like any other.
            asset.branch = department.branch
            if asset.status == AssetStatus.SPARE:
                asset.status = AssetStatus.IN_USE
        asset.save(update_fields=["department", "place", "branch", "status", "updated_at"])
        return AssetMove.objects.create(
            tenant=asset.tenant,
            asset=asset,
            department=department,
            place=place,
            note=(note or "").strip()[:200],
            moved_by=actor,
        )


@transaction.atomic
def dispose(asset, *, how, sold_for=0, on=None, actor=None):
    """Sold, scrapped, stolen. It stays on the register, worth nothing from here on."""
    if not (how or "").strip():
        raise InventoryError(_("Say what happened to it."))
    with tenant_context(asset.tenant):
        asset = _held(asset)
        on = on or timezone.localdate()
        if not asset.bought_on <= on <= timezone.localdate():
            raise InventoryError(_("That date is before it was bought, or has not come yet."))
        asset.status, asset.gone_on = AssetStatus.GONE, on
        asset.gone_how, asset.gone_for, asset.gone_by = how.strip()[:200], money(sold_for), actor
        asset.save()
        return asset


def gain_on_disposal(asset):
    return None if asset.gone_on is None else money(asset.gone_for - value_on(asset, asset.gone_on))


# ------------------------------------------------------------------ maintenance


@transaction.atomic
def report_job(asset, *, kind, problem, stops_use=False, actor=None):
    with tenant_context(asset.tenant):
        asset = _held(asset)
        job = MaintenanceJob(
            tenant=asset.tenant,
            asset=asset,
            kind=kind,
            problem=(problem or "").strip(),
            stops_use=stops_use,
            reported_by=actor,
        )
        job.full_clean(exclude=["tenant"])
        job.save()
        if stops_use and asset.status != AssetStatus.BROKEN:
            asset.status = AssetStatus.BROKEN
            asset.save(update_fields=["status", "updated_at"])
        return job


@transaction.atomic
def finish_job(job, *, work_done, done_by_name, cost=0, next_due_on=None, actor=None):
    if not (work_done or "").strip() or not (done_by_name or "").strip():
        raise InventoryError(_("Write what was done and who did it."))
    if next_due_on and next_due_on <= timezone.localdate():
        raise InventoryError(_("The next service has to be in the future."))
    with tenant_context(job.tenant):
        asset = _held(job.asset)
        job = MaintenanceJob.objects.select_for_update(of=("self",)).get(pk=job.pk)
        if job.done_at:
            raise InventoryError(_("That job is already finished."))
        job.done_at, job.closed_by = timezone.now(), actor
        job.work_done, job.done_by_name = work_done.strip()[:250], done_by_name.strip()[:120]
        job.cost = money(cost)
        job.save()
        # Another fault may still be keeping it out of use.
        still_broken = asset.jobs.filter(done_at__isnull=True, stops_use=True).exists()
        if asset.status == AssetStatus.BROKEN and not still_broken:
            asset.status = AssetStatus.IN_USE if asset.department_id else AssetStatus.SPARE
        every = asset.category.service_every_months
        if next_due_on:
            asset.service_due_on = next_due_on
        elif job.kind == JobKind.SERVICE:
            asset.service_due_on = add_months(timezone.localdate(), every) if every else None
        asset.save(update_fields=["status", "service_due_on", "updated_at"])
        return job


def needs_attention(days=ENDING_SOON_DAYS):
    """Cover about to lapse, services falling due and what is broken, soonest first."""
    today = timezone.localdate()
    by = today + timedelta(days=days)
    held = Asset.objects.held().select_related("category", "department")
    contracts = ServiceContract.objects.filter(ends_on__range=(today, by)).select_related("supplier")
    return {
        "warranties": list(held.filter(warranty_until__range=(today, by)).order_by("warranty_until")),
        "contracts": list(contracts),
        "services": list(held.filter(service_due_on__lte=by).order_by("service_due_on")),
        "broken": list(held.filter(status=AssetStatus.BROKEN)),
    }


def register_totals(assets):
    """Cost and worth today, by category, and altogether."""
    rows = {}
    for asset in assets:
        row = rows.setdefault(
            asset.category, {"category": asset.category, "count": 0, "cost": Decimal(0), "value": Decimal(0)}
        )
        row["count"] += 1
        row["cost"] += asset.cost
        row["value"] += value_on(asset)
    table = sorted(rows.values(), key=lambda row: -row["value"])
    for row in table:
        row["lost"] = row["cost"] - row["value"]
    return table, {
        "count": sum(row["count"] for row in table),
        **{key: money(sum(row[key] for row in table)) for key in ("cost", "value", "lost")},
    }
