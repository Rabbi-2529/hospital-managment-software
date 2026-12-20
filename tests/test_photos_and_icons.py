"""A member of staff's own picture, and the uploaded logo in the page's icons and link previews."""

import io

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

import pytest
from PIL import Image


def _png(name="pic.png", size=(64, 64)):
    buffer = io.BytesIO()
    Image.new("RGB", size, (14, 116, 144)).save(buffer, "PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


@pytest.fixture
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    settings.MEDIA_ACCEL_REDIRECT = ""
    cache.clear()
    return tmp_path


def test_staff_put_up_and_take_down_their_own_picture(client, admin_a, branch_a, media):
    client.force_login(admin_a)
    url = reverse("accounts:profile")
    response = client.post(
        url, {"full_name": admin_a.full_name, "phone": "", "language": "", "photo": _png()}
    )
    assert response.status_code == 302
    admin_a.refresh_from_db()
    assert admin_a.photo_url
    page = client.get(reverse("core:dashboard")).content.decode()
    assert 'class="user-avatar"' in page and admin_a.photo_url in page
    assert client.get(admin_a.photo_url).status_code == 200
    client.post(url, {"full_name": admin_a.full_name, "phone": "", "language": "", "remove_photo": "on"})
    admin_a.refresh_from_db()
    assert admin_a.photo_url == ""


def test_another_hospital_cannot_see_the_picture(client, admin_a, user_b, branch_a, media):
    client.force_login(admin_a)
    client.post(
        reverse("accounts:profile"), {"full_name": admin_a.full_name, "language": "", "photo": _png()}
    )
    admin_a.refresh_from_db()
    client.force_login(user_b)
    assert client.get(admin_a.photo_url).status_code == 404


def test_the_sign_in_page_uses_the_uploaded_logo_for_its_icons(client, platform_user, media):
    page = client.get(reverse("accounts:login")).content.decode()
    assert "icons/staff-32" in page and "og:image" not in page
    client.force_login(platform_user)
    client.post(
        reverse("platform:identity"),
        {"site_name": "IGL Web", "tagline": "Care", "logo": _png("logo.png", (400, 80))},
    )
    client.logout()
    page = client.get(reverse("accounts:login")).content.decode()
    assert 'rel="icon" href="/media/platform/branding/logo' in page
    assert "icons/staff-32" not in page
    assert 'property="og:image" content="http://testserver/media/platform/branding/logo' in page
    assert 'property="og:description" content="Care"' in page
    client.force_login(platform_user)
    client.post(
        reverse("platform:identity"), {"site_name": "IGL Web", "icon": _png("square.png", (192, 192))}
    )
    client.logout()
    page = client.get(reverse("accounts:login")).content.decode()
    assert 'rel="icon" href="/media/platform/branding/square' in page
    assert 'rel="apple-touch-icon" href="/media/platform/branding/square' in page
