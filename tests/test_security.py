"""Phase 23 hardening: headers, idle sign-out, sign-in limits, whose files are whose, uploads."""

import io
import time

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

import pytest

from apps.accounts.models import LoginActivity
from apps.core import uploads

pytestmark = pytest.mark.django_db


def _png():
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def real_cache(settings):
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    return tmp_path


# ------------------------------------------------------------------------- headers


def test_every_page_says_where_scripts_may_come_from(client):
    response = client.get(reverse("accounts:login"))
    policy = response.headers["Content-Security-Policy"]
    assert "default-src 'self'" in policy and "frame-ancestors 'none'" in policy
    assert "https://cdn.jsdelivr.net" in policy and "object-src 'none'" in policy
    assert response.headers["Referrer-Policy"] == "same-origin"
    assert "geolocation=()" in response.headers["Permissions-Policy"]


def test_the_policy_can_be_tried_out_first(client, settings):
    settings.CSP_REPORT_ONLY = True
    from apps.core import security

    middleware = security.SecurityHeadersMiddleware(
        lambda request: __import__("django.http").http.HttpResponse()
    )
    response = middleware(None)
    assert "Content-Security-Policy-Report-Only" in response.headers


# ------------------------------------------------------------------------ sessions


def test_a_session_left_alone_is_signed_out(client, user_a, settings):
    settings.SESSION_IDLE_MINUTES = 30
    client.force_login(user_a)
    assert client.get(reverse("core:dashboard")).status_code == 200
    session = client.session
    session["last_used"] = int(time.time()) - 31 * 60
    session.save()
    response = client.get(reverse("core:dashboard"))
    assert response.status_code == 302 and reverse("accounts:login") in response.url
    assert "_auth_user_id" not in client.session
    assert b"minutes without use" in client.get(response.url).content


def test_a_session_in_use_stays(client, user_a, settings):
    settings.SESSION_IDLE_MINUTES = 30
    client.force_login(user_a)
    session = client.session
    session["last_used"] = int(time.time()) - 29 * 60
    session.save()
    assert client.get(reverse("core:dashboard")).status_code == 200


# ------------------------------------------------------------------------- sign-in


def test_too_many_wrong_passwords_stop_the_tries(client, user_a, real_cache):
    url = reverse("accounts:login")
    for _ in range(8):
        client.post(url, {"username": user_a.email, "password": "wrong-one-000"})
    response = client.post(url, {"username": user_a.email, "password": "alpha-pass-123"})
    assert b"Too many wrong tries" in response.content
    assert "_auth_user_id" not in client.session
    assert LoginActivity.objects.filter(user=user_a, result="locked").exists()


def test_the_right_password_clears_the_count(client, user_a, real_cache):
    url = reverse("accounts:login")
    for _ in range(5):
        client.post(url, {"username": user_a.email, "password": "wrong-one-000"})
    client.post(url, {"username": user_a.email, "password": "alpha-pass-123"})
    client.logout()
    for _ in range(5):
        client.post(url, {"username": user_a.email, "password": "wrong-one-000"})
    response = client.post(url, {"username": user_a.email, "password": "alpha-pass-123"})
    assert response.status_code == 302


# --------------------------------------------------------------------------- files


def _put(media, path, data=b"%PDF-1.4 x"):
    full = media / path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_bytes(data)
    return f"/media/{path}"


def test_a_patients_papers_go_only_to_their_hospital(client, user_a, user_b, platform_user, media):
    url = _put(media, f"t/{user_a.tenant.slug}/patient-docs/report.pdf")
    assert client.get(url).status_code == 404
    client.force_login(user_b)
    assert client.get(url).status_code == 404
    client.force_login(user_a)
    response = client.get(url)
    assert response.status_code == 200 and response["Content-Disposition"].startswith("inline")
    assert b"".join(response.streaming_content) == b"%PDF-1.4 x"
    client.force_login(platform_user)
    assert client.get(url).status_code == 200


def test_a_logo_is_for_everybody(client, tenant_a, media):
    url = _put(media, f"t/{tenant_a.slug}/branding/logo.png", _png())
    assert client.get(url).status_code == 200


def test_no_climbing_out_of_the_media_folder(client, user_a, media):
    client.force_login(user_a)
    assert client.get(f"/media/t/{user_a.tenant.slug}/../../config/settings/base.py").status_code == 404


def test_anything_but_a_picture_or_pdf_is_downloaded_not_shown(client, user_a, media):
    url = _put(media, f"t/{user_a.tenant.slug}/staff/notes.txt", b"hello")
    client.force_login(user_a)
    assert client.get(url)["Content-Disposition"].startswith("attachment")


def test_behind_nginx_the_file_is_handed_over(client, user_a, media, settings):
    settings.MEDIA_ACCEL_REDIRECT = "/protected-media/"
    url = _put(media, f"t/{user_a.tenant.slug}/imaging/x.pdf")
    client.force_login(user_a)
    response = client.get(url)
    assert response["X-Accel-Redirect"] == f"/protected-media/t/{user_a.tenant.slug}/imaging/x.pdf"


# ------------------------------------------------------------------------- uploads


def test_a_page_called_a_picture_is_refused():
    fake = SimpleUploadedFile("chest.jpg", b"<html><script>alert(1)</script></html>", "image/jpeg")
    with pytest.raises(ValidationError):
        uploads.check_image(fake)
    with pytest.raises(ValidationError):
        uploads.check_document(fake)


def test_real_files_pass():
    uploads.check_image(SimpleUploadedFile("face.png", _png(), "image/png"))
    uploads.check_document(SimpleUploadedFile("report.pdf", b"%PDF-1.4 hello", "application/pdf"))
    uploads.check_document(SimpleUploadedFile("list.csv", b"name,phone\nRahim,017", "text/csv"))


def test_a_script_in_a_csv_is_refused():
    with pytest.raises(ValidationError):
        uploads.check_document(SimpleUploadedFile("list.csv", b"<script>x</script>", "text/csv"))


def test_too_big_is_refused(settings):
    settings.UPLOAD_MAX_MB = 0
    with pytest.raises(ValidationError):
        uploads.check_document(SimpleUploadedFile("report.pdf", b"%PDF-1.4 hello", "application/pdf"))


def test_the_virus_scanner_is_asked(settings):
    settings.UPLOAD_SCANNER = "tests.test_security.infected"
    with pytest.raises(ValidationError, match="virus"):
        uploads.check_document(SimpleUploadedFile("report.pdf", b"%PDF-1.4 hello", "application/pdf"))


def infected(upload):
    raise ValidationError("The file did not pass the virus scan.")


# -------------------------------------------------------------------- custom domains


def test_only_our_own_and_verified_domains_are_answered(client, tenant_a, settings):
    from apps.tenants.models import TenantDomain

    settings.CUSTOM_DOMAINS_ENABLED = True
    settings.ALLOWED_HOSTS = ["*"]
    settings.HOST_PATTERNS = ["testserver", ".example.com"]
    settings.BASE_DOMAIN = "example.com"
    TenantDomain.objects.create(tenant=tenant_a, hostname="care.alpha.test", is_verified=True)
    TenantDomain.objects.create(tenant=tenant_a, hostname="new.alpha.test", is_verified=False)
    login = reverse("accounts:login")
    assert client.get(login, HTTP_HOST="alpha.example.com").status_code == 200
    assert client.get(login, HTTP_HOST="care.alpha.test").status_code == 200
    assert client.get(login, HTTP_HOST="new.alpha.test").status_code == 400
    assert client.get(login, HTTP_HOST="evil.test").status_code == 400


def test_a_certificate_is_asked_for_only_for_our_names(client, tenant_a, settings):
    from apps.tenants.models import TenantDomain

    settings.BASE_DOMAIN = "example.com"
    TenantDomain.objects.create(tenant=tenant_a, hostname="care.alpha.test", is_verified=True)
    check = reverse("domain_check")
    assert client.get(check, {"domain": "care.alpha.test"}).status_code == 200
    assert client.get(check, {"domain": f"{tenant_a.slug}.example.com"}).status_code == 200
    assert client.get(check, {"domain": "nobody.example.com"}).status_code == 404
    assert client.get(check, {"domain": "evil.test"}).status_code == 404
