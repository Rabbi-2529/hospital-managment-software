"""Phase 1: access state, the gate, feature flags, and SaaS invoicing."""

from datetime import date, timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

import pytest

from apps.subscriptions import services as billing
from apps.subscriptions.models import (
    BillingPeriod,
    EventKind,
    InvoiceStatus,
    PaymentMethod,
    Plan,
    PlatformInvoice,
    SubscriptionEvent,
)
from apps.subscriptions.states import (
    LOCKED_STATES,
    READ_ONLY_STATES,
    WORKING_STATES,
    AccessState,
    Lifecycle,
    compute_access_state,
    grace_days,
)
from apps.subscriptions.usage import usage_for
from apps.tenants.models import Tenant

TODAY = timezone.localdate()


@pytest.fixture
def plan(db):
    return Plan.objects.create(
        name="Clinic",
        slug="clinic",
        price=Decimal("9500.00"),
        period=BillingPeriod.MONTHLY,
        trial_days=14,
        modules=["opd", "pharmacy", "billing"],
        max_users=30,
    )


@pytest.fixture
def yearly_plan(db):
    return Plan.objects.create(
        name="Group", slug="group", price=Decimal("120000.00"), period=BillingPeriod.YEARLY
    )


# ===================================================================== access state
class TestAccessState:
    """The rule is written twice -- once in Python, once in SQL. These keep them honest."""

    CASES = [
        # (lifecycle, trial_ends_at offset, paid_until offset, expected)
        (Lifecycle.ACTIVE, 7, None, AccessState.TRIAL),
        (Lifecycle.ACTIVE, 0, None, AccessState.TRIAL),  # last day of the trial
        (Lifecycle.ACTIVE, -1, None, AccessState.GRACE),
        (Lifecycle.ACTIVE, -1000, None, AccessState.EXPIRED),
        (Lifecycle.ACTIVE, None, 30, AccessState.ACTIVE),
        (Lifecycle.ACTIVE, None, 0, AccessState.ACTIVE),  # paid through today
        (Lifecycle.ACTIVE, None, -1, AccessState.GRACE),
        (Lifecycle.ACTIVE, None, -1000, AccessState.EXPIRED),
        (Lifecycle.ACTIVE, -30, 30, AccessState.ACTIVE),  # paid after a trial
        (Lifecycle.SUSPENDED, None, 300, AccessState.SUSPENDED),  # suspension beats a paid date
        (Lifecycle.PENDING, 30, None, AccessState.PENDING),
        (Lifecycle.CANCELLED, None, 300, AccessState.EXPIRED),
        (Lifecycle.ACTIVE, None, None, AccessState.PENDING),  # never activated
    ]

    @staticmethod
    def _offset(days):
        return None if days is None else TODAY + timedelta(days=days)

    @pytest.mark.parametrize("lifecycle,trial,paid,expected", CASES)
    def test_python_rule(self, lifecycle, trial, paid, expected):
        assert (
            compute_access_state(
                lifecycle=lifecycle,
                trial_ends_at=self._offset(trial),
                paid_until=self._offset(paid),
            )
            == expected
        )

    @pytest.mark.parametrize("lifecycle,trial,paid,expected", CASES)
    def test_sql_rule_agrees_with_the_python_one(self, db, lifecycle, trial, paid, expected):
        """If these ever disagree, a hospital's list badge contradicts its own screen."""
        tenant = Tenant.objects.create(
            name="Case Hospital",
            slug=f"case-{lifecycle}-{trial}-{paid}".replace("None", "x"),
            lifecycle=lifecycle,
            trial_ends_at=self._offset(trial),
            paid_until=self._offset(paid),
            suspended_reason="testing" if lifecycle == Lifecycle.SUSPENDED else "",
        )
        annotated = Tenant.objects.with_access_state().get(pk=tenant.pk)
        assert annotated.access_state_sql == expected
        assert tenant.access_state == annotated.access_state_sql

    def test_grace_window_is_exactly_the_configured_length(self, db):
        tenant = Tenant.objects.create(
            name="Edge", slug="edge", paid_until=TODAY - timedelta(days=grace_days())
        )
        assert tenant.access_state == AccessState.GRACE

        tenant.paid_until = TODAY - timedelta(days=grace_days() + 1)
        assert tenant.access_state == AccessState.EXPIRED

    @pytest.mark.parametrize("state", list(AccessState))
    def test_every_state_lands_in_exactly_one_bucket(self, state):
        """A state in no bucket is a hole in the gate; in two, a contradiction."""
        buckets = sum([state in WORKING_STATES, state in READ_ONLY_STATES, state in LOCKED_STATES])
        assert buckets == 1, f"{state} is in {buckets} buckets, not 1"


# ====================================================================== feature flags
class TestFeatureFlags:
    def test_a_hospital_gets_what_its_plan_includes(self, tenant_a, plan):
        tenant_a.plan = plan
        assert tenant_a.can("pharmacy") is True
        assert tenant_a.can("radiology") is False

    def test_no_plan_means_no_modules(self, tenant_a):
        assert tenant_a.can("opd") is False

    def test_an_override_beats_the_plan_in_both_directions(self, tenant_a, plan):
        tenant_a.plan = plan
        tenant_a.feature_overrides = {"radiology": True, "pharmacy": False}
        assert tenant_a.can("radiology") is True
        assert tenant_a.can("pharmacy") is False

    def test_clearing_an_override_hands_the_decision_back_to_the_plan(self, tenant_a, plan):
        tenant_a.plan = plan
        tenant_a.save()
        billing.set_feature_override(tenant_a, "pharmacy", False)
        assert tenant_a.can("pharmacy") is False
        billing.set_feature_override(tenant_a, "pharmacy", None)
        assert tenant_a.can("pharmacy") is True

    def test_a_locked_hospital_has_no_modules_at_all(self, tenant_a, plan):
        tenant_a.plan = plan
        billing.suspend(tenant_a, "unpaid")
        assert tenant_a.can("pharmacy") is False

    def test_overrides_are_recorded(self, tenant_a, as_tenant):
        billing.set_feature_override(tenant_a, "lab", True)
        with as_tenant(tenant_a):
            assert SubscriptionEvent.objects.filter(kind=EventKind.NOTE).exists()


# ========================================================================= services
class TestSubscriptionServices:
    def test_start_trial_sets_the_window_and_logs_it(self, tenant_a, plan, as_tenant):
        billing.start_trial(tenant_a, plan=plan)
        tenant_a.refresh_from_db()
        assert tenant_a.trial_ends_at == TODAY + timedelta(days=14)
        assert tenant_a.access_state == AccessState.TRIAL
        with as_tenant(tenant_a):
            assert SubscriptionEvent.objects.filter(kind=EventKind.TRIAL_STARTED).exists()

    def test_extending_early_adds_to_the_existing_date_not_to_today(self, tenant_a):
        """Renewing a month early must not cost the customer those days."""
        tenant_a.paid_until = TODAY + timedelta(days=20)
        tenant_a.save()
        billing.extend_access(tenant_a, days=30)
        tenant_a.refresh_from_db()
        assert tenant_a.paid_until == TODAY + timedelta(days=50)

    def test_extending_a_lapsed_account_starts_from_today(self, tenant_a):
        tenant_a.paid_until = TODAY - timedelta(days=60)
        tenant_a.save()
        billing.extend_access(tenant_a, days=30)
        tenant_a.refresh_from_db()
        assert tenant_a.paid_until == TODAY + timedelta(days=30)

    def test_suspend_then_reactivate_round_trips(self, tenant_a):
        billing.suspend(tenant_a, "non-payment")
        assert tenant_a.access_state == AccessState.SUSPENDED
        assert tenant_a.suspended_reason == "non-payment"

        billing.reactivate(tenant_a)
        tenant_a.refresh_from_db()
        assert tenant_a.lifecycle == Lifecycle.ACTIVE
        assert tenant_a.suspended_reason == ""

    def test_every_state_change_leaves_a_trail(self, tenant_a, plan, as_tenant):
        billing.start_trial(tenant_a, plan=plan)
        billing.change_plan(tenant_a, plan)
        billing.extend_access(tenant_a, days=30)
        billing.suspend(tenant_a, "testing")
        billing.reactivate(tenant_a)
        with as_tenant(tenant_a):
            kinds = set(SubscriptionEvent.objects.values_list("kind", flat=True))
        assert {
            EventKind.TRIAL_STARTED,
            EventKind.PLAN_CHANGED,
            EventKind.EXTENDED,
            EventKind.SUSPENDED,
            EventKind.REACTIVATED,
        } <= kinds


class TestInvoicing:
    def test_invoice_numbers_restart_for_each_hospital(self, tenant_a, tenant_b, plan):
        """Shared numbering would leak the customer count to every customer."""
        first = billing.issue_invoice(tenant_a, plan=plan)
        second = billing.issue_invoice(tenant_a, plan=plan)
        other = billing.issue_invoice(tenant_b, plan=plan)
        assert (first.number, second.number, other.number) == ("INV-0001", "INV-0002", "INV-0001")

    def test_totals_account_for_discount_and_tax(self, tenant_a, plan, as_tenant):
        invoice = billing.issue_invoice(
            tenant_a,
            plan=plan,
            amount=Decimal("1000.00"),
            discount=Decimal("100.00"),
            tax=Decimal("150.00"),
        )
        assert invoice.total == Decimal("1050.00")
        with as_tenant(tenant_a):
            assert invoice.balance == Decimal("1050.00")

    def test_a_part_payment_does_not_buy_a_period(self, tenant_a, plan, as_tenant):
        before = tenant_a.paid_until
        invoice = billing.issue_invoice(tenant_a, plan=plan, amount=Decimal("1000.00"))
        billing.record_payment(invoice, amount=Decimal("400.00"), method=PaymentMethod.BANK)
        tenant_a.refresh_from_db()
        invoice.refresh_from_db()
        with as_tenant(tenant_a):
            assert invoice.balance == Decimal("600.00")
        assert invoice.status != InvoiceStatus.PAID
        assert tenant_a.paid_until == before, "a part payment must not buy a period"

    def test_reading_a_balance_with_no_tenant_active_raises_instead_of_lying(self, tenant_a, plan):
        """Regression guard: it used to report a settled invoice as entirely unpaid."""
        from apps.core.tenancy import TenantMissingError

        invoice = billing.issue_invoice(tenant_a, plan=plan, amount=Decimal("1000.00"))
        billing.record_payment(invoice, amount=Decimal("1000.00"), method=PaymentMethod.CASH)
        with pytest.raises(TenantMissingError):
            _ = invoice.balance

    def test_settling_an_invoice_extends_access_to_the_period_it_covers(self, tenant_a, plan):
        end = TODAY + timedelta(days=30)
        invoice = billing.issue_invoice(
            tenant_a, plan=plan, period_start=TODAY, period_end=end, amount=Decimal("500.00")
        )
        billing.record_payment(invoice, amount=Decimal("500.00"), method=PaymentMethod.BKASH)
        tenant_a.refresh_from_db()
        invoice.refresh_from_db()
        assert invoice.status == InvoiceStatus.PAID  # noqa: S101
        assert tenant_a.paid_until == end
        assert tenant_a.access_state == AccessState.ACTIVE

    def test_invoicing_without_a_plan_is_refused(self, tenant_a):
        with pytest.raises(ValueError):
            billing.issue_invoice(tenant_a)

    def test_overdue_sweep_only_touches_sent_invoices(self, tenant_a, plan, as_tenant):
        with as_tenant(tenant_a):
            late = billing.issue_invoice(tenant_a, plan=plan, due_in_days=0, status=InvoiceStatus.SENT)
            PlatformInvoice.objects.filter(pk=late.pk).update(due_on=TODAY - timedelta(days=3))
            draft = billing.issue_invoice(tenant_a, plan=plan, status=InvoiceStatus.DRAFT)
            PlatformInvoice.objects.filter(pk=draft.pk).update(due_on=TODAY - timedelta(days=3))

            billing.refresh_overdue_invoices(tenant_a)
            assert PlatformInvoice.objects.get(pk=late.pk).status == InvoiceStatus.OVERDUE
            assert PlatformInvoice.objects.get(pk=draft.pk).status == InvoiceStatus.DRAFT

    def test_invoices_are_tenant_scoped_like_any_other_record(self, tenant_a, tenant_b, plan, as_tenant):
        billing.issue_invoice(tenant_a, plan=plan)
        billing.issue_invoice(tenant_b, plan=plan)
        with as_tenant(tenant_a):
            assert PlatformInvoice.objects.count() == 1
            assert PlatformInvoice.objects.first().tenant_id == tenant_a.pk


class TestMonthlyPrice:
    def test_a_yearly_plan_is_normalised_for_mrr(self, yearly_plan):
        assert yearly_plan.monthly_price == Decimal("10000.00")

    def test_a_monthly_plan_is_itself(self, plan):
        assert plan.monthly_price == plan.price


# =========================================================================== the gate
@pytest.mark.django_db
class TestSubscriptionGate:
    def _sign_in(self, client, user):
        client.force_login(user)
        return client

    def test_a_working_hospital_is_untouched(self, client, admin_a, tenant_a, plan):
        billing.start_trial(tenant_a, plan=plan)
        self._sign_in(client, admin_a)
        assert client.get(reverse("core:dashboard")).status_code == 200

    def test_a_suspended_hospital_is_sent_to_the_locked_screen(self, client, admin_a, tenant_a):
        billing.suspend(tenant_a, "non-payment")
        self._sign_in(client, admin_a)
        response = client.get(reverse("core:dashboard"))
        assert response.status_code == 302
        assert response["Location"] == reverse("subscription:locked")

    def test_the_locked_screen_itself_stays_reachable(self, client, admin_a, tenant_a):
        """Otherwise a suspended hospital loops forever and can never read why."""
        billing.suspend(tenant_a, "non-payment")
        self._sign_in(client, admin_a)
        response = client.get(reverse("subscription:locked"))
        assert response.status_code == 200
        assert b"non-payment" in response.content

    def test_signing_out_still_works_when_locked(self, client, admin_a, tenant_a):
        billing.suspend(tenant_a, "non-payment")
        self._sign_in(client, admin_a)
        assert client.post(reverse("accounts:logout")).status_code == 302

    def test_an_expired_hospital_can_read_but_not_write(self, client, admin_a, tenant_a):
        """Records must stay readable. Losing a patient's history over a late invoice
        would be indefensible, and in places unlawful."""
        tenant_a.paid_until = TODAY - timedelta(days=400)
        tenant_a.save()
        self._sign_in(client, admin_a)

        assert client.get(reverse("core:dashboard")).status_code == 200
        write = client.post(reverse("accounts:user_add"), {})
        assert write.status_code == 302
        assert write["Location"] == reverse("subscription:overview")

    def test_a_hospital_in_grace_keeps_working(self, client, admin_a, tenant_a):
        tenant_a.paid_until = TODAY - timedelta(days=1)
        tenant_a.save()
        self._sign_in(client, admin_a)
        assert client.get(reverse("core:dashboard")).status_code == 200
        assert tenant_a.access_state == AccessState.GRACE

    def test_platform_staff_are_never_gated(self, client, platform_user, tenant_a):
        billing.suspend(tenant_a, "non-payment")
        self._sign_in(client, platform_user)
        assert client.get(reverse("platform:home")).status_code == 200

    def test_the_banner_tells_a_hospital_in_grace_what_is_happening(self, client, admin_a, tenant_a):
        tenant_a.paid_until = TODAY - timedelta(days=2)
        tenant_a.save()
        self._sign_in(client, admin_a)
        response = client.get(reverse("core:dashboard"))
        assert b"overdue" in response.content.lower()


# ============================================================================== usage
@pytest.mark.django_db
class TestUsage:
    def test_counts_staff_against_the_plan(self, tenant_a, admin_a, plan):
        tenant_a.plan = plan
        tenant_a.save()
        rows = {row["name"]: row for row in usage_for(tenant_a)}
        assert rows["users"]["used"] == 1
        assert rows["users"]["limit"] == 30
        assert rows["users"]["over"] is False

    def test_a_counter_whose_module_is_unbuilt_reports_nothing_rather_than_zero(self, tenant_a, monkeypatch):
        """A plan limit for a module nobody has built yet must not read as zero used.

        Written against a made-up counter rather than whichever phase happens to be
        unfinished: this test used to assert that `patients` was pending, and went red
        the day Phase 7 landed, which told us nothing about the mechanism it guards.
        """
        from apps.subscriptions import usage as usage_module

        monkeypatch.setattr(usage_module, "COUNTERS", [("ambulances", "fleet.Ambulance", "max_users")])
        rows = {row["name"]: row for row in usage_for(tenant_a)}
        assert rows["ambulances"]["pending"] is True
        assert rows["ambulances"]["used"] is None
        assert rows["ambulances"]["over"] is False

    def test_counts_patients_against_the_plan(self, tenant_a, plan, branch_a):
        from apps.patients.services import register_patient

        tenant_a.plan = plan
        tenant_a.save()
        register_patient(
            tenant=tenant_a,
            branch=branch_a,
            full_name="Counted Patient",
            gender="female",
            date_of_birth=date(1990, 1, 1),
        )
        rows = {row["name"]: row for row in usage_for(tenant_a)}
        assert rows["patients"]["used"] == 1
        assert rows["patients"]["pending"] is False

    def test_going_over_a_limit_is_flagged(self, tenant_a, admin_a, plan):
        plan.max_users = 1
        plan.save()
        tenant_a.plan = plan
        tenant_a.save()
        get_user_model_create(tenant_a, "second@alpha.test")
        rows = {row["name"]: row for row in usage_for(tenant_a)}
        assert rows["users"]["over"] is True

    def test_usage_counts_only_this_hospital(self, tenant_a, tenant_b, admin_a, admin_b, plan):
        tenant_a.plan = plan
        tenant_a.save()
        rows = {row["name"]: row for row in usage_for(tenant_a)}
        assert rows["users"]["used"] == 1


def get_user_model_create(tenant, email):
    from django.contrib.auth import get_user_model

    return get_user_model().objects.create_user(
        email=email, password="another-pass-123", full_name="Second Person", tenant=tenant
    )
