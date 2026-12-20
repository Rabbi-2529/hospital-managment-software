"""Hospital sign-in passwords set from the platform console, for servers whose email is not set up."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.urls import reverse

import pytest

from apps.subscriptions.models import BillingPeriod, Plan
from apps.tenants.models import Tenant

GOOD = "Lake-view-2026!"


@pytest.fixture
def plan(db):
    return Plan.objects.create(
        name="Clinic", slug="clinic", price=Decimal("100"), period=BillingPeriod.MONTHLY, modules=["opd"]
    )


def _new(client, plan, **extra):
    data = {"name": "Gamma Clinic", "slug": "gamma", "email": "admin@gamma.test", "plan": plan.pk}
    return client.post(reverse("platform:tenant_create"), {**data, **extra})


def test_a_new_hospital_can_have_its_administrators_password(client, platform_user, plan):
    client.force_login(platform_user)
    response = _new(client, plan, admin_password=GOOD, admin_password2=GOOD)
    assert response.status_code == 302
    admin = get_user_model().objects.get(email="admin@gamma.test")
    assert admin.check_password(GOOD)


def test_without_one_the_administrator_waits_for_a_reset_link(client, platform_user, plan):
    client.force_login(platform_user)
    assert _new(client, plan).status_code == 302
    assert not get_user_model().objects.get(email="admin@gamma.test").has_usable_password()


def test_the_two_passwords_must_match_and_be_strong(client, platform_user, plan):
    client.force_login(platform_user)
    assert _new(client, plan, admin_password=GOOD, admin_password2=GOOD + "x").status_code == 200
    assert _new(client, plan, admin_password="12345678", admin_password2="12345678").status_code == 200
    assert not Tenant.objects.filter(slug="gamma").exists()


def test_the_console_sets_a_hospital_accounts_password(client, platform_user, tenant_a, admin_a):
    client.force_login(platform_user)
    url = reverse("platform:tenant_password", args=[tenant_a.pk])
    page = client.get(url)
    assert page.status_code == 200
    assert page.context["form"].fields["user"].initial == admin_a.pk
    response = client.post(url, {"user": admin_a.pk, "password": GOOD, "password2": GOOD})
    assert response.status_code == 302
    admin_a.refresh_from_db()
    assert admin_a.check_password(GOOD)
    assert (
        reverse("platform:tenant_password", args=[tenant_a.pk]).encode()
        in client.get(reverse("platform:tenant_detail", args=[tenant_a.pk])).content
    )


def test_only_that_hospitals_accounts_can_be_chosen(client, platform_user, tenant_a, admin_a, user_b):
    client.force_login(platform_user)
    url = reverse("platform:tenant_password", args=[tenant_a.pk])
    response = client.post(url, {"user": user_b.pk, "password": GOOD, "password2": GOOD})
    assert response.status_code == 200
    user_b.refresh_from_db()
    assert not user_b.check_password(GOOD)
    response = client.post(url, {"user": platform_user.pk, "password": GOOD, "password2": GOOD})
    assert response.status_code == 200


def test_a_hospital_administrator_cannot_reach_it(client, tenant_a, admin_a):
    client.force_login(admin_a)
    assert client.get(reverse("platform:tenant_password", args=[tenant_a.pk])).status_code == 403


# ------------------------------------------------------------------ the system's own name and logo
def _png():
    import io

    from django.core.files.uploadedfile import SimpleUploadedFile

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (120, 40), (14, 116, 144)).save(buffer, "PNG")
    return SimpleUploadedFile("logo.png", buffer.getvalue(), content_type="image/png")


@pytest.fixture
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    settings.MEDIA_ACCEL_REDIRECT = ""
    from django.core.cache import cache

    cache.clear()
    return tmp_path


def test_root_names_the_system_and_the_sign_in_page_shows_it(client, platform_user, media):
    client.force_login(platform_user)
    url = reverse("platform:identity")
    assert client.get(url).status_code == 200
    response = client.post(
        url,
        {"site_name": "IGL Hospital Software", "site_short_name": "IGL HMS", "tagline": "", "logo": _png()},
    )
    assert response.status_code == 302
    console = client.get(url).content.decode()
    assert "IGL HMS" in console and "platform/branding/" in console
    client.logout()
    page = client.get(reverse("accounts:login")).content.decode()
    assert "IGL Hospital Software" in page
    from apps.platform.models import PlatformIdentity

    logo = PlatformIdentity.current().logo
    assert client.get(logo.url).status_code == 200  # open to all: it is on the sign-in page


def test_the_logo_can_be_removed(client, platform_user, media):
    client.force_login(platform_user)
    url = reverse("platform:identity")
    client.post(url, {"site_name": "IGL", "logo": _png()})
    client.post(url, {"site_name": "IGL", "remove_logo": "on"})
    from apps.platform.models import PlatformIdentity

    assert not PlatformIdentity.current().logo


def test_a_hospital_keeps_its_own_name(client, platform_user, admin_a, media):
    client.force_login(platform_user)
    client.post(reverse("platform:identity"), {"site_name": "IGL Hospital Software"})
    client.force_login(admin_a)
    page = client.get(reverse("core:dashboard")).content.decode()
    assert "IGL Hospital Software" not in page


def test_only_platform_staff_name_the_system(client, admin_a):
    client.force_login(admin_a)
    assert client.get(reverse("platform:identity")).status_code == 403
