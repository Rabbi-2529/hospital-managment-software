"""Phase 5: the public website, signup and onboarding.

The promise this phase makes is specific -- a stranger signs up and lands in a working,
branded hospital in a couple of minutes -- so most of this walks that path end to end.
"""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core import mail
from django.urls import reverse

import pytest

from apps.branding.services import resolve_branding
from apps.core.tenancy import tenant_context
from apps.public.models import DemoRequest, SignupRequest, SignupStatus
from apps.subscriptions import services as billing
from apps.subscriptions.models import BillingPeriod, Plan
from apps.subscriptions.states import AccessState
from apps.tenants.models import Tenant
from apps.tenants.services import RESERVED_SLUGS, SlugUnavailable, check_slug, suggest_slug

GOOD_PASSWORD = "wards-and-theatres-42"


@pytest.fixture
def plan(db):
    return Plan.objects.create(
        name="Clinic",
        slug="clinic",
        price=Decimal("9500.00"),
        period=BillingPeriod.MONTHLY,
        trial_days=14,
        modules=["opd", "billing"],
        is_public=True,
    )


@pytest.fixture
def private_plan(db):
    return Plan.objects.create(name="Bespoke", slug="bespoke", price=Decimal("1.00"), is_public=False)


def signup_payload(**overrides):
    data = {
        "hospital_name": "City General Hospital",
        "slug": "city-general",
        "admin_name": "Dr Rahim Uddin",
        "admin_email": "rahim@citygeneral.test",
        "phone": "01700000000",
        "country": "Bangladesh",
    }
    data.update(overrides)
    return data


@pytest.mark.django_db
class TestMarketingPages:
    @pytest.mark.parametrize(
        "name",
        [
            "public:home",
            "public:features",
            "public:pricing",
            "public:contact",
            "public:signup",
            "public:terms",
            "public:privacy",
        ],
    )
    def test_a_stranger_can_read_them(self, client, name):
        assert client.get(reverse(name)).status_code == 200

    def test_the_site_root_is_the_marketing_page(self, client):
        assert client.get("/").status_code == 200

    def test_hospital_staff_landing_on_the_root_go_to_their_dashboard(self, client, admin_a):
        client.force_login(admin_a)
        response = client.get(reverse("core:home"))
        assert response["Location"] == reverse("core:dashboard")

    def test_platform_staff_landing_on_the_root_go_to_the_console(self, client, platform_user):
        client.force_login(platform_user)
        response = client.get(reverse("core:home"))
        assert response["Location"] == reverse("platform:home")

    def test_prices_come_from_the_database_not_the_template(self, client, plan):
        """A price typed into HTML disagrees with the invoice sooner or later."""
        response = client.get(reverse("public:pricing"))
        assert b"9500" in response.content
        plan.price = Decimal("11000.00")
        plan.save()
        assert b"11000" in client.get(reverse("public:pricing")).content

    def test_a_private_plan_is_not_advertised(self, client, plan, private_plan):
        response = client.get(reverse("public:pricing"))
        assert b"Bespoke" not in response.content
        assert b"Clinic" in response.content

    def test_the_comparison_table_lines_up_with_the_plans(self, client, plan):
        response = client.get(reverse("public:pricing"))
        rows = response.context["module_rows"]
        assert rows, "no modules listed"
        for row in rows:
            assert len(row["cells"]) == len(response.context["plans"])


@pytest.mark.django_db
class TestDemoRequests:
    def test_a_demo_request_is_recorded(self, client):
        client.post(
            reverse("public:contact"),
            {
                "name": "Dr Karim",
                "hospital": "Hope Clinic",
                "email": "k@hope.test",
                "phone": "01811111111",
                "beds": 40,
                "message": "Interested",
            },
        )
        assert DemoRequest.objects.filter(hospital="Hope Clinic").exists()

    def test_the_platform_team_can_mark_it_handled(self, client, platform_user):
        demo = DemoRequest.objects.create(name="A", hospital="B", email="c@d.test")
        client.force_login(platform_user)
        client.post(reverse("platform:demo_handled", args=[demo.pk]))
        demo.refresh_from_db()
        assert demo.is_handled is True


@pytest.mark.django_db
class TestSlugRules:
    def test_a_reserved_address_is_refused(self):
        for reserved in ["www", "admin", "billing", "api"]:
            assert reserved in RESERVED_SLUGS
            with pytest.raises(SlugUnavailable):
                check_slug(reserved)

    def test_a_taken_address_is_refused(self, tenant_a):
        with pytest.raises(SlugUnavailable):
            check_slug(tenant_a.slug)

    def test_too_short_is_refused(self):
        with pytest.raises(SlugUnavailable):
            check_slug("ab")

    def test_a_free_address_comes_back_normalised(self):
        assert check_slug("  City General!  ") == "city-general"

    def test_a_suggestion_avoids_what_is_taken(self, tenant_a):
        assert suggest_slug(tenant_a.name) != tenant_a.slug

    def test_the_live_check_answers_without_leaking_anything(self, client, tenant_a):
        taken = client.get(reverse("public:slug_available"), {"slug": tenant_a.slug}).json()
        free = client.get(reverse("public:slug_available"), {"slug": "brand-new-clinic"}).json()
        assert taken["available"] is False
        assert free["available"] is True
        assert tenant_a.name not in str(taken)


@pytest.mark.django_db
class TestSignup:
    def test_signing_up_creates_a_request_and_nothing_else(self, client, plan):
        """A hospital built before the address is confirmed is a hospital anyone can
        create in someone else's name -- and the address they wanted is burnt."""
        response = client.post(reverse("public:signup"), signup_payload(plan=plan.pk))
        assert response.status_code == 302
        signup = SignupRequest.objects.get(admin_email="rahim@citygeneral.test")
        assert signup.status == SignupStatus.UNVERIFIED
        assert Tenant.objects.filter(slug="city-general").exists() is False
        assert get_user_model().objects.filter(email="rahim@citygeneral.test").exists() is False

    def test_it_sends_a_verification_email(self, client, plan):
        client.post(reverse("public:signup"), signup_payload(plan=plan.pk))
        assert len(mail.outbox) == 1
        signup = SignupRequest.objects.get()
        assert signup.token in mail.outbox[0].body

    def test_a_taken_address_is_rejected_on_the_form(self, client, tenant_a):
        response = client.post(reverse("public:signup"), signup_payload(slug=tenant_a.slug))
        assert response.status_code == 200
        assert b"already taken" in response.content
        assert SignupRequest.objects.count() == 0

    def test_an_email_that_already_has_an_account_is_rejected(self, client, admin_a):
        response = client.post(reverse("public:signup"), signup_payload(admin_email=admin_a.email))
        assert response.status_code == 200
        assert SignupRequest.objects.count() == 0

    def test_the_setup_page_is_closed_until_the_email_is_verified(self, client, plan):
        client.post(reverse("public:signup"), signup_payload(plan=plan.pk))
        signup = SignupRequest.objects.get()
        response = client.get(reverse("public:signup_setup", args=[signup.token]))
        assert response.status_code == 302
        assert response["Location"] == reverse("public:signup_check_email")

    def test_verifying_opens_the_setup_page(self, client, plan):
        client.post(reverse("public:signup"), signup_payload(plan=plan.pk))
        signup = SignupRequest.objects.get()
        response = client.get(reverse("public:signup_verify", args=[signup.token]))
        signup.refresh_from_db()
        assert signup.status == SignupStatus.VERIFIED
        assert response["Location"] == reverse("public:signup_setup", args=[signup.token])
        assert client.get(reverse("public:signup_setup", args=[signup.token])).status_code == 200

    def test_an_unknown_token_is_a_404(self, client):
        assert client.get(reverse("public:signup_verify", args=["nonsense"])).status_code == 404


@pytest.mark.django_db
class TestOnboarding:
    def _verified_signup(self, client, plan):
        client.post(reverse("public:signup"), signup_payload(plan=plan.pk))
        signup = SignupRequest.objects.get()
        client.get(reverse("public:signup_verify", args=[signup.token]))
        signup.refresh_from_db()
        return signup

    def _finish(self, client, signup, **overrides):
        data = {
            "password1": GOOD_PASSWORD,
            "password2": GOOD_PASSWORD,
            "palette": "royal-indigo",
            "phone": "01700000000",
            "address": "12 Hospital Road, Dhaka",
            "accept_terms": "on",
        }
        data.update(overrides)
        return client.post(reverse("public:signup_setup", args=[signup.token]), data)

    def test_finishing_setup_builds_a_working_branded_hospital(self, client, plan):
        signup = self._verified_signup(client, plan)
        response = self._finish(client, signup)
        assert response.status_code == 302
        assert response["Location"] == reverse("core:dashboard")

        tenant = Tenant.objects.get(slug="city-general")
        assert tenant.plan == plan
        assert tenant.access_state == AccessState.TRIAL

        with tenant_context(tenant):
            from apps.accounts.models import Role

            assert Role.objects.count() >= 1, "a new hospital arrives with its roles"
        branding = resolve_branding(tenant=tenant)
        assert branding.site.site_name == "City General Hospital"
        assert branding.theme["primary"] == "#4f46e5", "the palette they chose should be live"

    def test_they_are_signed_in_at_the_end_not_shown_another_form(self, client, plan):
        signup = self._verified_signup(client, plan)
        self._finish(client, signup)
        dashboard = client.get(reverse("core:dashboard"))
        assert dashboard.status_code == 200
        assert dashboard.wsgi_request.user.email == "rahim@citygeneral.test"

    def test_the_first_user_is_an_administrator_of_their_own_hospital(self, client, plan):
        signup = self._verified_signup(client, plan)
        self._finish(client, signup)
        admin = get_user_model().objects.get(email="rahim@citygeneral.test")
        assert admin.tenant.slug == "city-general"
        assert admin.has_perm("accounts.view_user")

    def test_the_signup_is_marked_provisioned_and_linked(self, client, plan):
        signup = self._verified_signup(client, plan)
        self._finish(client, signup)
        signup.refresh_from_db()
        assert signup.status == SignupStatus.PROVISIONED
        assert signup.tenant is not None

    def test_a_weak_password_is_refused(self, client, plan):
        signup = self._verified_signup(client, plan)
        response = self._finish(client, signup, password1="password", password2="password")
        assert response.status_code == 200
        assert Tenant.objects.filter(slug="city-general").exists() is False

    def test_mismatched_passwords_are_refused(self, client, plan):
        signup = self._verified_signup(client, plan)
        response = self._finish(client, signup, password2="something-else-entirely")
        assert response.status_code == 200
        assert Tenant.objects.filter(slug="city-general").exists() is False

    def test_the_terms_must_be_accepted(self, client, plan):
        signup = self._verified_signup(client, plan)
        data = {"password1": GOOD_PASSWORD, "password2": GOOD_PASSWORD, "palette": "royal-indigo"}
        response = client.post(reverse("public:signup_setup", args=[signup.token]), data)
        assert response.status_code == 200
        assert Tenant.objects.filter(slug="city-general").exists() is False

    def test_setting_up_twice_does_not_make_a_second_hospital(self, client, plan):
        signup = self._verified_signup(client, plan)
        self._finish(client, signup)
        client.logout()
        response = self._finish(client, signup)
        assert response.status_code == 302
        assert response["Location"] == reverse("accounts:login")
        assert Tenant.objects.filter(slug="city-general").count() == 1

    def test_an_address_taken_in_the_meantime_is_handled_with_a_suggestion(self, client, plan):
        """Two people can sign up wanting the same address; the second must not 500."""
        signup = self._verified_signup(client, plan)
        Tenant.objects.create(name="Someone Else", slug="city-general")
        response = self._finish(client, signup)
        assert response.status_code == 200
        assert b"already taken" in response.content

    def test_a_new_hospital_is_isolated_from_the_existing_ones(self, client, plan, tenant_a, admin_a):
        signup = self._verified_signup(client, plan)
        self._finish(client, signup)
        new_tenant = Tenant.objects.get(slug="city-general")
        with tenant_context(new_tenant):
            staff = get_user_model().objects.filter(tenant=new_tenant)
            assert staff.count() == 1
            assert admin_a not in staff


@pytest.mark.django_db
def test_the_whole_journey_from_stranger_to_dashboard(client, plan):
    """The phase's own acceptance test, walked in order."""
    assert client.get(reverse("public:pricing")).status_code == 200

    client.post(reverse("public:signup"), signup_payload(plan=plan.pk))
    signup = SignupRequest.objects.get()
    assert Tenant.objects.count() == 0

    client.get(reverse("public:signup_verify", args=[signup.token]))
    client.post(
        reverse("public:signup_setup", args=[signup.token]),
        {
            "password1": GOOD_PASSWORD,
            "password2": GOOD_PASSWORD,
            "palette": "emerald-care",
            "accept_terms": "on",
        },
    )

    dashboard = client.get(reverse("core:dashboard"))
    assert dashboard.status_code == 200
    assert b"City General Hospital" in dashboard.content
    assert Tenant.objects.get().access_state == AccessState.TRIAL


@pytest.mark.django_db
class TestPublicSiteBranding:
    """The vendor's own site must never wear a customer's identity."""

    @pytest.mark.parametrize(
        "name",
        [
            "public:home",
            "public:pricing",
            "public:features",
            "public:signup",
            "public:terms",
            "public:privacy",
        ],
    )
    def test_it_shows_the_platform_not_the_signed_in_hospital(self, client, admin_a, tenant_a, name):
        from apps.branding.services import get_site_identity

        with tenant_context(tenant_a):
            identity = get_site_identity(tenant_a)
            identity.site_name = "Alpha General Hospital"
            identity.save()

        client.force_login(admin_a)
        response = client.get(reverse(name))
        assert response.status_code == 200
        assert b"Alpha General Hospital" not in response.content

    def test_it_does_the_same_for_an_anonymous_visitor(self, client):
        response = client.get(reverse("public:home"))
        assert response.context["brand"].site_name
        assert response.status_code == 200


@pytest.mark.django_db
class TestSignupWithoutChoosingAPlan:
    """Picking a plan is optional on the way in -- people want to look first.

    The browser walk-through found that leaving it blank produced a hospital with no
    trial, which reads as "never activated" and locked the administrator out of the
    thing they had just signed up for, on the very first screen.
    """

    def test_a_trial_still_starts(self, client, plan):
        client.post(reverse("public:signup"), signup_payload())  # no plan field at all
        signup = SignupRequest.objects.get()
        assert signup.plan is None
        client.get(reverse("public:signup_verify", args=[signup.token]))
        client.post(
            reverse("public:signup_setup", args=[signup.token]),
            {
                "password1": GOOD_PASSWORD,
                "password2": GOOD_PASSWORD,
                "palette": "clinical-teal",
                "accept_terms": "on",
            },
        )
        tenant = Tenant.objects.get(slug="city-general")
        assert tenant.access_state == AccessState.TRIAL
        assert tenant.is_working is True

    def test_they_land_on_a_usable_dashboard_not_the_locked_screen(self, client, plan):
        client.post(reverse("public:signup"), signup_payload())
        signup = SignupRequest.objects.get()
        client.get(reverse("public:signup_verify", args=[signup.token]))
        client.post(
            reverse("public:signup_setup", args=[signup.token]),
            {
                "password1": GOOD_PASSWORD,
                "password2": GOOD_PASSWORD,
                "palette": "clinical-teal",
                "accept_terms": "on",
            },
        )
        response = client.get(reverse("core:dashboard"), follow=True)
        assert response.status_code == 200
        assert response.redirect_chain == [], "a brand new hospital must not be locked"

    def test_the_featured_plan_is_the_one_they_get(self, client, plan):
        featured = Plan.objects.create(
            name="Clinic Plus",
            slug="clinic-plus",
            price=Decimal("12000.00"),
            trial_days=21,
            is_public=True,
            is_featured=True,
        )
        client.post(reverse("public:signup"), signup_payload())
        signup = SignupRequest.objects.get()
        client.get(reverse("public:signup_verify", args=[signup.token]))
        client.post(
            reverse("public:signup_setup", args=[signup.token]),
            {
                "password1": GOOD_PASSWORD,
                "password2": GOOD_PASSWORD,
                "palette": "clinical-teal",
                "accept_terms": "on",
            },
        )
        assert Tenant.objects.get(slug="city-general").plan == featured

    def test_even_with_no_plans_on_file_the_hospital_works(self, client, db):
        """A fresh install that has not seeded a catalogue must still not lock people out."""
        assert Plan.objects.count() == 0
        client.post(reverse("public:signup"), signup_payload())
        signup = SignupRequest.objects.get()
        client.get(reverse("public:signup_verify", args=[signup.token]))
        client.post(
            reverse("public:signup_setup", args=[signup.token]),
            {
                "password1": GOOD_PASSWORD,
                "password2": GOOD_PASSWORD,
                "palette": "clinical-teal",
                "accept_terms": "on",
            },
        )
        tenant = Tenant.objects.get(slug="city-general")
        assert tenant.plan is None
        assert tenant.is_working is True


PUBLIC_ROUTES = [
    "public:home",
    "public:features",
    "public:pricing",
    "public:contact",
    "public:contact_thanks",
    "public:signup",
    "public:signup_check_email",
    "public:terms",
    "public:privacy",
]


@pytest.mark.django_db
@pytest.mark.parametrize("name", PUBLIC_ROUTES)
def test_every_public_page_opens_for_a_stranger(client, plan, name):
    assert client.get(reverse(name)).status_code == 200


@pytest.mark.django_db
@pytest.mark.parametrize("name", PUBLIC_ROUTES)
def test_every_public_page_opens_while_signed_in(client, admin_a, plan, name):
    """Signed-in visitors read the marketing site too, and it must not break on them."""
    client.force_login(admin_a)
    assert client.get(reverse(name)).status_code == 200


@pytest.mark.django_db
def test_the_subscription_pages_open(client, admin_a, tenant_a, plan):
    from apps.subscriptions.models import PlatformInvoice

    billing.issue_invoice(tenant_a, plan=plan, amount=Decimal("9500.00"))
    client.force_login(admin_a)
    assert client.get(reverse("subscription:overview")).status_code == 200
    # A working hospital has no business on the locked screen.
    assert client.get(reverse("subscription:locked")).status_code == 302
    data = client.get(reverse("subscription:invoice_data")).json()
    assert len(data["data"]) == 1
    with tenant_context(tenant_a):  # the manager is scoped; the test is not a request
        invoice = PlatformInvoice.objects.get()
    detail = client.get(reverse("subscription:invoice_detail", args=[invoice.pk]))
    assert detail.status_code == 200


@pytest.mark.django_db
def test_a_locked_hospital_is_told_why(client, admin_a, tenant_a):
    from apps.subscriptions import services as svc

    svc.suspend(tenant_a, "Unpaid since October")
    client.force_login(admin_a)
    response = client.get(reverse("subscription:locked"))
    assert response.status_code == 200
    assert b"Unpaid since October" in response.content

    # And every other page sends them there rather than half-working.
    bounced = client.get(reverse("accounts:user_list"))
    assert bounced.status_code == 302
    assert bounced["Location"] == reverse("subscription:locked")
