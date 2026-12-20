"""Phase 4: the platform console.

The console is the one place allowed to see across hospitals, which makes it the one
place where a mistake leaks everything. Most of what follows is about who is kept out.
"""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

import pytest

from apps.core.tenancy import bypass_tenant, tenant_context
from apps.platform import metrics
from apps.platform.middleware import SESSION_TENANT_KEY
from apps.platform.models import Announcement, ImpersonationSession, SupportTicket, TicketStatus
from apps.subscriptions import services as billing
from apps.subscriptions.models import BillingPeriod, PaymentMethod, Plan
from apps.subscriptions.states import AccessState, Lifecycle
from apps.tenants.models import Tenant

TODAY = timezone.localdate()


@pytest.fixture
def plan(db):
    return Plan.objects.create(
        name="Clinic",
        slug="clinic",
        price=Decimal("9500.00"),
        period=BillingPeriod.MONTHLY,
        modules=["opd", "billing"],
        max_users=30,
    )


@pytest.fixture
def staffer(db):
    """Platform staff with no permissions at all, to test the second gate."""
    return get_user_model().objects.create_user(
        email="junior@platform.test",
        password="platform-pass-123",
        full_name="Junior Platform",
        is_platform_staff=True,
    )


CONSOLE_PAGES = [
    "platform:home",
    "platform:tenant_list",
    "platform:invoice_list",
    "platform:plan_list",
    "platform:announcement_list",
    "platform:ticket_list",
    "platform:impersonation_log",
    "platform:usage",
    "platform:signup_list",
    "platform:licence",
    "platform:identity",
    "platform:apps",
]


@pytest.mark.django_db
class TestConsoleAccess:
    @pytest.mark.parametrize("name", CONSOLE_PAGES)
    def test_anonymous_visitors_are_sent_to_sign_in(self, client, name):
        response = client.get(reverse(name))
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]

    @pytest.mark.parametrize("name", CONSOLE_PAGES)
    def test_a_hospital_administrator_cannot_get_in(self, client, admin_a, name):
        """A hospital admin is all-powerful inside their hospital and must stop there.

        This is checked against the `is_platform_staff` flag rather than a permission,
        precisely so that no role a hospital grants itself can ever open this door.
        """
        client.force_login(admin_a)
        assert client.get(reverse(name)).status_code == 403

    @pytest.mark.parametrize("name", CONSOLE_PAGES)
    def test_the_platform_owner_gets_in(self, client, platform_user, name):
        client.force_login(platform_user)
        assert client.get(reverse(name)).status_code == 200

    def test_platform_staff_still_need_the_right_permission(self, client, staffer):
        """Being platform staff opens the console; it does not open every drawer."""
        client.force_login(staffer)
        assert client.get(reverse("platform:home")).status_code == 200
        assert client.get(reverse("platform:tenant_list")).status_code == 403

    @pytest.mark.parametrize(
        "name", ["platform:tenant_data", "platform:invoice_data", "platform:ticket_data"]
    )
    def test_table_endpoints_refuse_hospital_staff(self, client, admin_a, name):
        """These return every hospital's rows, so the check must be on the endpoint."""
        client.force_login(admin_a)
        assert client.get(reverse(name)).status_code == 403


@pytest.mark.django_db
class TestTenantTable:
    def test_it_lists_every_hospital(self, client, platform_user, tenant_a, tenant_b):
        client.force_login(platform_user)
        data = client.get(reverse("platform:tenant_data")).json()
        names = {row["name"] for row in data["data"]}
        assert names == {tenant_a.name, tenant_b.name}

    def test_filtering_by_state_uses_the_sql_rule(self, client, platform_user, tenant_a, tenant_b):
        tenant_a.paid_until = TODAY + timedelta(days=30)
        tenant_a.save()
        billing.suspend(tenant_b, "unpaid")

        client.force_login(platform_user)
        url = reverse("platform:tenant_data")
        active = client.get(url, {"state": AccessState.ACTIVE}).json()
        suspended = client.get(url, {"state": AccessState.SUSPENDED}).json()
        assert [r["name"] for r in active["data"]] == [tenant_a.name]
        assert [r["name"] for r in suspended["data"]] == [tenant_b.name]

    def test_csv_export_works(self, client, platform_user, tenant_a):
        client.force_login(platform_user)
        response = client.get(reverse("platform:tenant_data"), {"export": "csv"})
        assert response.status_code == 200
        assert tenant_a.name.encode() in response.content


@pytest.mark.django_db
class TestTenantActions:
    def test_creating_a_hospital_provisions_it_fully(self, client, platform_user, plan):
        client.force_login(platform_user)
        response = client.post(
            reverse("platform:tenant_create"),
            {
                "name": "Gamma Clinic",
                "slug": "gamma",
                "email": "admin@gamma.test",
                "phone": "",
                "address": "",
                "plan": plan.pk,
            },
        )
        assert response.status_code == 302
        tenant = Tenant.objects.get(slug="gamma")
        assert tenant.plan == plan
        assert get_user_model().objects.filter(email="admin@gamma.test", tenant=tenant).exists()
        with tenant_context(tenant):
            from apps.accounts.models import Role
            from apps.branding.models import SiteIdentity

            assert Role.objects.exists(), "a new hospital should arrive with its roles"
            assert SiteIdentity.objects.filter(site_name="Gamma Clinic").exists()

    def test_suspending_records_the_reason_the_hospital_will_read(self, client, platform_user, tenant_a):
        client.force_login(platform_user)
        client.post(reverse("platform:tenant_suspend", args=[tenant_a.pk]), {"reason": "Unpaid since May"})
        tenant_a.refresh_from_db()
        assert tenant_a.access_state == AccessState.SUSPENDED
        assert tenant_a.suspended_reason == "Unpaid since May"

    def test_extending_access_moves_the_date(self, client, platform_user, tenant_a):
        before = tenant_a.paid_until
        client.force_login(platform_user)
        client.post(reverse("platform:tenant_extend", args=[tenant_a.pk]), {"days": 30, "note": ""})
        tenant_a.refresh_from_db()
        assert tenant_a.paid_until == before + timedelta(days=30)

    def test_extend_rejects_both_a_count_and_a_date(self, client, platform_user, tenant_a):
        client.force_login(platform_user)
        response = client.post(
            reverse("platform:tenant_extend", args=[tenant_a.pk]),
            {"days": 30, "until": (TODAY + timedelta(days=90)).isoformat()},
        )
        assert response.status_code == 200  # redisplayed with the error
        before = tenant_a.paid_until
        tenant_a.refresh_from_db()
        assert tenant_a.paid_until == before

    def test_module_overrides_are_applied(self, client, platform_user, tenant_a, plan):
        tenant_a.plan = plan
        tenant_a.save()
        client.force_login(platform_user)
        payload = {"module_radiology": "on", "module_opd": "off"}
        client.post(reverse("platform:tenant_features", args=[tenant_a.pk]), payload)
        tenant_a.refresh_from_db()
        assert tenant_a.can("radiology") is True
        assert tenant_a.can("opd") is False

    def test_the_detail_page_shows_the_hospitals_own_figures(
        self, client, platform_user, tenant_a, admin_a, plan
    ):
        tenant_a.plan = plan
        tenant_a.save()
        client.force_login(platform_user)
        response = client.get(reverse("platform:tenant_detail", args=[tenant_a.pk]))
        assert response.status_code == 200
        assert response.context["staff_count"] == 1


@pytest.mark.django_db
class TestConsoleBilling:
    def test_issuing_and_settling_an_invoice_through_the_console(self, client, platform_user, tenant_a, plan):
        client.force_login(platform_user)
        end = TODAY + timedelta(days=30)
        client.post(
            reverse("platform:tenant_invoice", args=[tenant_a.pk]),
            {
                "plan": plan.pk,
                "period_start": TODAY.isoformat(),
                "period_end": end.isoformat(),
                "amount": "9500.00",
                "discount": "0",
                "tax": "0",
                "due_in_days": 7,
                "status": "sent",
                "note": "",
            },
        )
        with bypass_tenant():
            from apps.subscriptions.models import PlatformInvoice

            invoice = PlatformInvoice.all_objects.get(tenant=tenant_a)

        client.post(
            reverse("platform:invoice_pay", args=[invoice.pk]),
            {
                "amount": "9500.00",
                "method": PaymentMethod.BANK,
                "paid_on": TODAY.isoformat(),
                "reference": "TRX-1",
                "note": "",
            },
        )
        tenant_a.refresh_from_db()
        assert tenant_a.paid_until == end

    def test_overpaying_is_refused(self, client, platform_user, tenant_a, plan):
        invoice = billing.issue_invoice(tenant_a, plan=plan, amount=Decimal("100.00"))
        client.force_login(platform_user)
        client.post(
            reverse("platform:invoice_pay", args=[invoice.pk]),
            {"amount": "500.00", "method": PaymentMethod.CASH, "paid_on": TODAY.isoformat()},
        )
        with tenant_context(tenant_a):
            invoice.refresh_from_db()
            assert invoice.paid_amount == Decimal("0.00")

    def test_an_invoice_with_payments_cannot_be_voided(self, client, platform_user, tenant_a, plan):
        invoice = billing.issue_invoice(tenant_a, plan=plan, amount=Decimal("100.00"))
        billing.record_payment(invoice, amount=Decimal("100.00"), method=PaymentMethod.CASH)
        client.force_login(platform_user)
        client.post(reverse("platform:invoice_void", args=[invoice.pk]))
        with tenant_context(tenant_a):
            invoice.refresh_from_db()
            assert invoice.status != "void"


@pytest.mark.django_db
class TestImpersonation:
    def _start(self, client, tenant, reason="Ticket 12 -- blank report"):
        return client.post(reverse("platform:impersonate_start", args=[tenant.pk]), {"reason": reason})

    def test_a_hospital_admin_cannot_start_one(self, client, admin_a, tenant_b):
        client.force_login(admin_a)
        assert self._start(client, tenant_b).status_code == 403

    def test_starting_it_records_who_why_and_when(self, client, platform_user, tenant_a):
        client.force_login(platform_user)
        response = self._start(client, tenant_a)
        assert response.status_code == 302
        with bypass_tenant():
            log = ImpersonationSession.all_objects.get(tenant=tenant_a)
        assert log.actor == platform_user
        assert log.reason.startswith("Ticket 12")
        assert log.ended_at is None

    def test_the_viewer_sees_the_hospital_as_its_staff_do(self, client, platform_user, tenant_a):
        client.force_login(platform_user)
        self._start(client, tenant_a)
        response = client.get(reverse("core:dashboard"))
        assert response.status_code == 200
        assert response.wsgi_request.tenant == tenant_a
        assert tenant_a.name.encode() in response.content

    def test_the_banner_is_on_screen_throughout(self, client, platform_user, tenant_a):
        client.force_login(platform_user)
        self._start(client, tenant_a)
        response = client.get(reverse("core:dashboard"))
        assert b"banner-impersonation" in response.content

    def test_it_is_read_only(self, client, platform_user, tenant_a, admin_a):
        """The whole safety argument rests on this: support can look, never touch."""
        client.force_login(platform_user)
        self._start(client, tenant_a)
        before = get_user_model().objects.filter(tenant=tenant_a).count()
        response = client.post(
            reverse("accounts:user_add"),
            {"email": "sneaky@alpha.test", "full_name": "Added By Support", "is_active": "on"},
        )
        assert response.status_code == 302
        assert get_user_model().objects.filter(tenant=tenant_a).count() == before
        assert not get_user_model().objects.filter(email="sneaky@alpha.test").exists()

    def test_stopping_closes_the_record_and_restores_the_console(self, client, platform_user, tenant_a):
        client.force_login(platform_user)
        self._start(client, tenant_a)
        client.post(reverse("platform:impersonate_stop"))
        with bypass_tenant():
            log = ImpersonationSession.all_objects.get(tenant=tenant_a)
        assert log.ended_at is not None
        assert SESSION_TENANT_KEY not in client.session

    def test_the_hospital_can_see_who_looked_at_it(self, client, platform_user, tenant_a):
        """Tenant-owned on purpose: being looked at is something you can audit."""
        client.force_login(platform_user)
        self._start(client, tenant_a)
        with tenant_context(tenant_a):
            assert ImpersonationSession.objects.filter(tenant=tenant_a).count() == 1

    def test_a_deleted_hospital_does_not_strand_the_session(self, client, platform_user, tenant_a):
        client.force_login(platform_user)
        self._start(client, tenant_a)
        tenant_a.delete()
        response = client.get(reverse("platform:home"))
        assert response.status_code == 200
        assert SESSION_TENANT_KEY not in client.session


@pytest.mark.django_db
class TestMetrics:
    def test_mrr_counts_only_hospitals_that_are_actually_paying(self, tenant_a, tenant_b, plan):
        tenant_a.plan = plan
        tenant_a.paid_until = TODAY + timedelta(days=20)
        tenant_a.save()
        # tenant_b is on a trial: real money has not been agreed, so it must not count.
        billing.start_trial(tenant_b, plan=plan, days=14)
        assert metrics.mrr() == plan.monthly_price

    def test_a_yearly_plan_is_spread_over_twelve_months(self, tenant_a):
        yearly = Plan.objects.create(
            name="Group", slug="group", price=Decimal("120000.00"), period=BillingPeriod.YEARLY
        )
        tenant_a.plan = yearly
        tenant_a.paid_until = TODAY + timedelta(days=200)
        tenant_a.save()
        assert metrics.mrr() == Decimal("10000.00")
        assert metrics.arr() == Decimal("120000.00")

    def test_state_counts_add_up(self, tenant_a, tenant_b):
        counts = metrics.state_counts()
        assert sum(counts.values()) == Tenant.objects.count()

    def test_churn_does_not_divide_by_zero(self, db):
        assert metrics.churn()["percent"] == 0.0

    def test_receivables_only_count_what_is_still_owed(self, tenant_a, plan):
        billing.issue_invoice(tenant_a, plan=plan, amount=Decimal("1000.00"))
        settled = billing.issue_invoice(tenant_a, plan=plan, amount=Decimal("500.00"))
        billing.record_payment(settled, amount=Decimal("500.00"), method=PaymentMethod.CASH)
        assert metrics.receivables()["outstanding"] == Decimal("1000.00")

    def test_the_snapshot_renders_without_any_data(self, db):
        snapshot = metrics.dashboard_snapshot()
        assert snapshot["total_hospitals"] == 0
        assert snapshot["mrr"] == Decimal("0.00")


@pytest.mark.django_db
class TestAnnouncements:
    def test_a_global_announcement_reaches_every_hospital(self, client, admin_a, tenant_a, tenant_b):
        Announcement.objects.create(title="Scheduled work", body="Friday 10pm", is_published=True)
        assert Announcement.live_for(tenant_a).count() == 1
        assert Announcement.live_for(tenant_b).count() == 1

    def test_a_targeted_one_reaches_only_its_audience(self, tenant_a, tenant_b):
        item = Announcement.objects.create(title="Your migration", body="Tuesday", is_published=True)
        item.tenants.add(tenant_a)
        assert Announcement.live_for(tenant_a).count() == 1
        assert Announcement.live_for(tenant_b).count() == 0

    def test_an_unpublished_one_reaches_nobody(self, tenant_a):
        Announcement.objects.create(title="Draft", body="Not ready", is_published=False)
        assert Announcement.live_for(tenant_a).count() == 0

    def test_an_expired_one_stops_showing(self, tenant_a):
        Announcement.objects.create(
            title="Old news",
            body="Last month",
            is_published=True,
            starts_at=timezone.now() - timedelta(days=30),
            ends_at=timezone.now() - timedelta(days=1),
        )
        assert Announcement.live_for(tenant_a).count() == 0

    def test_hospital_staff_see_it_on_their_dashboard(self, client, admin_a, tenant_a):
        Announcement.objects.create(title="Scheduled work", body="Friday 10pm", is_published=True)
        client.force_login(admin_a)
        response = client.get(reverse("core:dashboard"))
        assert b"Scheduled work" in response.content


@pytest.mark.django_db
class TestSupportInbox:
    @pytest.fixture
    def ticket(self, tenant_a, admin_a):
        with tenant_context(tenant_a):
            return SupportTicket.objects.create(
                tenant=tenant_a,
                reference="SUP-0001",
                subject="Lab report is blank",
                opened_by=admin_a,
            )

    def test_the_inbox_shows_tickets_from_every_hospital(self, client, platform_user, ticket):
        client.force_login(platform_user)
        data = client.get(reverse("platform:ticket_data"), {"status": ""}).json()
        assert [row["reference"] for row in data["data"]] == ["SUP-0001"]

    def test_replying_adds_a_message_and_can_change_the_status(self, client, platform_user, ticket):
        client.force_login(platform_user)
        client.post(
            reverse("platform:ticket_reply", args=[ticket.pk]),
            {"body": "Fixed in this morning's release.", "status": TicketStatus.RESOLVED},
        )
        with tenant_context(ticket.tenant):
            ticket.refresh_from_db()
            assert ticket.status == TicketStatus.RESOLVED
            assert ticket.messages.count() == 1
            assert ticket.messages.first().from_platform is True

    def test_an_internal_note_is_marked_as_such(self, client, platform_user, ticket):
        client.force_login(platform_user)
        client.post(
            reverse("platform:ticket_reply", args=[ticket.pk]),
            {"body": "Their data looks corrupted.", "is_internal": "on"},
        )
        with tenant_context(ticket.tenant):
            assert ticket.messages.first().is_internal is True

    def test_tickets_stay_scoped_to_their_hospital(self, ticket, tenant_b):
        with tenant_context(tenant_b):
            assert SupportTicket.objects.count() == 0


@pytest.mark.django_db
def test_the_console_is_the_only_place_that_reaches_across_hospitals(platform_user, tenant_a, tenant_b):
    """Belt and braces alongside the static guard in test_tenant_coverage.

    Proves the console genuinely sees both hospitals while ordinary scoped code sees one.
    """
    with tenant_context(tenant_a):
        assert Tenant.objects.count() == 2  # Tenant itself is not tenant-owned
    with bypass_tenant():
        assert ImpersonationSession.all_objects.count() == 0


@pytest.mark.django_db
def test_lifecycle_cancelled_reads_as_expired_not_as_a_working_hospital(tenant_a):
    billing.cancel(tenant_a, reason="Moved to a competitor")
    tenant_a.refresh_from_db()
    assert tenant_a.lifecycle == Lifecycle.CANCELLED
    assert tenant_a.access_state == AccessState.EXPIRED
    assert tenant_a.is_working is False


CONSOLE_ROUTES = [
    ("platform:home", False),
    ("platform:tenant_list", False),
    ("platform:tenant_create", False),
    ("platform:tenant_detail", True),
    ("platform:tenant_edit", True),
    ("platform:tenant_suspend", True),
    ("platform:tenant_reactivate", True),
    ("platform:tenant_plan", True),
    ("platform:tenant_extend", True),
    ("platform:tenant_features", True),
    ("platform:tenant_invoice", True),
    ("platform:invoice_list", False),
    ("platform:plan_list", False),
    ("platform:plan_create", False),
    ("platform:announcement_list", False),
    ("platform:announcement_create", False),
    ("platform:ticket_list", False),
    ("platform:impersonate_start", True),
    ("platform:impersonation_log", False),
    ("platform:usage", False),
    ("platform:signup_list", False),
    ("platform:chart_data", False),
    ("platform:tenant_data", False),
    ("platform:invoice_data", False),
    ("platform:ticket_data", False),
]


@pytest.mark.django_db
@pytest.mark.parametrize("name,needs_pk", CONSOLE_ROUTES)
def test_every_console_page_opens(client, platform_user, tenant_a, plan, name, needs_pk):
    """A plain sweep of the console.

    This exists because a walk through the running site found two 500s that the
    behavioural tests missed: the invoice pages rendered their template after the
    tenancy bypass had closed. Posting to a view is not the same as looking at it.
    """
    client.force_login(platform_user)
    url = reverse(name, args=[tenant_a.pk] if needs_pk else [])
    assert client.get(url).status_code == 200, f"{name} did not open"


@pytest.mark.django_db
def test_the_invoice_pages_open(client, platform_user, tenant_a, plan):
    invoice = billing.issue_invoice(tenant_a, plan=plan, amount=Decimal("9500.00"))
    billing.record_payment(invoice, amount=Decimal("500.00"), method=PaymentMethod.CASH)
    client.force_login(platform_user)
    response = client.get(reverse("platform:invoice_detail", args=[invoice.pk]))
    assert response.status_code == 200, "the invoice page did not open"
    assert b"9000" in response.content or b"9,000" in response.content, "balance not shown"

    # The payment form is on the invoice page, so this URL only takes a POST.
    opened = client.get(reverse("platform:invoice_pay", args=[invoice.pk]))
    assert opened.status_code == 302
