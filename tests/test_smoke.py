"""The app boots, the database answers, and the plumbing is wired."""

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.utils import IntegrityError

import pytest

from apps.core.tenancy import get_current_tenant

pytestmark = pytest.mark.django_db


def test_healthz_reports_ok(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_the_site_root_is_the_public_homepage(client):
    """From Phase 5 "/" belongs to the marketing site, not to a redirect."""
    response = client.get("/")
    assert response.status_code == 200


def test_the_router_sends_hospital_staff_to_their_dashboard(client, user_a):
    client.force_login(user_a)
    response = client.get("/home/")
    assert response.status_code == 302
    assert response["Location"].endswith("/dashboard/")


def test_the_router_sends_an_anonymous_visitor_to_the_public_site(client):
    response = client.get("/home/")
    assert response.status_code == 302
    assert response["Location"] == "/"


def test_unknown_url_returns_404(client):
    assert client.get("/no-such-page/").status_code == 404


class TestUserModel:
    def test_hospital_user_needs_a_hospital(self, tenant_a):
        User = get_user_model()
        user = User(email="nobody@test.test", full_name="No Hospital")
        with pytest.raises(ValidationError):
            user.full_clean()

    def test_platform_staff_must_not_have_a_hospital(self, tenant_a):
        User = get_user_model()
        with pytest.raises(IntegrityError):
            User.objects.create_user(
                email="mixed@test.test",
                password="x-long-password-1",
                full_name="Mixed Up",
                tenant=tenant_a,
                is_platform_staff=True,
            )

    def test_superuser_is_platform_staff_without_a_hospital(self, platform_user):
        assert platform_user.is_platform_staff is True
        assert platform_user.tenant_id is None
        assert platform_user.is_superuser is True

    def test_email_is_normalised_and_lowercased(self, tenant_a):
        user = get_user_model().objects.create_user(
            email="Mixed.Case@Example.COM",
            password="x-long-password-1",
            full_name="Case Test",
            tenant=tenant_a,
        )
        assert user.email == "mixed.case@example.com"


class TestTenantMiddleware:
    def test_activates_the_logged_in_users_hospital(self, client, user_a, tenant_a):
        client.force_login(user_a)
        response = client.get("/dashboard/")
        assert response.wsgi_request.tenant == tenant_a

    def test_anonymous_visitor_has_no_tenant(self, client):
        response = client.get("/")
        assert response.wsgi_request.tenant is None

    def test_context_is_cleared_after_the_request(self, client, user_a):
        client.force_login(user_a)
        client.get("/dashboard/")
        assert get_current_tenant() is None

    def test_platform_staff_get_no_tenant(self, client, platform_user):
        client.force_login(platform_user)
        response = client.get("/")
        assert response.wsgi_request.tenant is None


def test_the_production_settings_load():
    """Nothing else here uses them, so a missing name would first show on the live server."""
    import os
    import subprocess
    import sys

    from django.conf import settings

    done = subprocess.run(
        [sys.executable, "manage.py", "check", "--settings=config.settings.prod"],
        cwd=settings.BASE_DIR,
        env={**os.environ, "SECRET_KEY": "x" * 60},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
