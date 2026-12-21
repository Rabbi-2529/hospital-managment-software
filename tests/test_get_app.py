"""Get the app: what the platform's owner puts up in the console, every hospital's staff download."""

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse

import pytest

from apps.platform.models import AppDownload, AppKind

APK = b"PK\x03\x04" + b"\x00" * 200
EXE = b"MZ" + b"\x00" * 200


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    settings.MEDIA_ACCEL_REDIRECT = ""
    return tmp_path


def upload(client, kind, name, content, **extra):
    data = {"file": SimpleUploadedFile(name, content), "link": "", "version": "1.0", "note": "", **extra}
    return client.post(reverse("platform:app_edit", args=[kind]), data)


def test_any_member_of_staff_finds_the_page_and_the_top_bar_button(client, user_a):
    client.force_login(user_a)  # no permissions at all
    page = client.get(reverse("core:get_app"))
    assert page.status_code == 200
    html = page.content.decode()
    assert "Install it from this browser" in html and "data-install-app" in html
    assert "No Android app has been put up yet" in html
    assert "http://testserver" in html  # the server to type into an app
    assert reverse("core:get_app") in client.get(reverse("core:dashboard")).content.decode()


def test_the_console_puts_up_an_android_app_and_staff_download_it(client, platform_user, user_a):
    client.force_login(platform_user)
    assert client.get(reverse("platform:apps")).status_code == 200
    response = upload(client, AppKind.STAFF_ANDROID, "hospital.apk", APK)
    assert response.status_code == 302
    row = AppDownload.objects.get(kind=AppKind.STAFF_ANDROID)
    assert row.file.name.startswith("platform/apps/") and row.version == "1.0"

    client.force_login(user_a)
    html = client.get(reverse("core:get_app")).content.decode()
    assert "Download for Android" in html and row.file.url in html
    client.logout()  # the patient app's link goes to patients too: open to all
    got = client.get(row.file.url)
    assert got.status_code == 200
    assert got["Content-Type"] == "application/vnd.android.package-archive"
    assert got["Content-Disposition"].startswith("attachment")


def test_only_the_right_kind_of_file_is_taken(client, platform_user):
    client.force_login(platform_user)
    assert upload(client, AppKind.STAFF_ANDROID, "hospital.exe", EXE).status_code == 200
    assert (
        upload(client, AppKind.STAFF_ANDROID, "hospital.apk", b"<html>not an app</html>").status_code == 200
    )
    assert upload(client, AppKind.STAFF_WINDOWS, "Setup.exe", APK).status_code == 200
    assert not AppDownload.objects.exists()
    assert upload(client, AppKind.STAFF_WINDOWS, "Setup.exe", EXE).status_code == 302


def test_a_new_build_replaces_the_old_file(client, platform_user, media):
    client.force_login(platform_user)
    upload(client, AppKind.STAFF_ANDROID, "hospital-1.apk", APK)
    first = AppDownload.objects.get().file.name
    upload(client, AppKind.STAFF_ANDROID, "hospital-2.apk", APK, version="2.0")
    row = AppDownload.objects.get()
    assert row.version == "2.0" and row.file.name != first
    assert not (media / first).exists() and (media / row.file.name).exists()


def test_a_big_installer_can_be_a_link(client, platform_user, user_a):
    client.force_login(platform_user)
    response = client.post(
        reverse("platform:app_edit", args=[AppKind.STAFF_WINDOWS]),
        {"link": "https://downloads.example.com/Hospital-Setup.exe", "version": "1.0", "note": ""},
    )
    assert response.status_code == 302
    client.force_login(user_a)
    html = client.get(reverse("core:get_app")).content.decode()
    assert "Download for Windows" in html and "https://downloads.example.com/Hospital-Setup.exe" in html


def test_hospital_staff_cannot_change_the_apps(client, admin_a):
    client.force_login(admin_a)
    assert client.get(reverse("platform:apps")).status_code in (302, 403, 404)
    assert upload(client, AppKind.STAFF_ANDROID, "x.apk", APK).status_code in (302, 403, 404)
    assert not AppDownload.objects.exists()


def test_the_server_command_puts_a_big_installer_in_place(db, tmp_path, capsys):
    installer = tmp_path / "Hospital-Setup-1.0.0.exe"
    installer.write_bytes(EXE)
    call_command("app_downloads", "put", "staff_windows", str(installer), "--app-version", "1.0.0")
    row = AppDownload.objects.get(kind=AppKind.STAFF_WINDOWS)
    assert row.file and row.version == "1.0.0"
    call_command("app_downloads", "list")
    assert "staff_windows" in capsys.readouterr().out
    wrong = tmp_path / "notes.txt"
    wrong.write_text("hello")
    with pytest.raises(CommandError):
        call_command("app_downloads", "put", "staff_android", str(wrong))
    call_command("app_downloads", "remove", "staff_windows")
    assert not AppDownload.objects.get(kind=AppKind.STAFF_WINDOWS).url


def test_the_public_website_shows_the_apps_without_download_buttons(client, db):
    AppDownload.objects.create(kind=AppKind.STAFF_ANDROID, link="https://example.com/hospital.apk")
    page = client.get(reverse("public:home")).content.decode()
    assert "bi-android2" in page and "Web application" in page and "Android app" in page
    assert "example.com/hospital.apk" not in page and "Download" not in page


WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 64


def test_the_tour_video_goes_on_the_public_website(client, db, tmp_path, media, capsys):
    page = client.get(reverse("public:home")).content.decode()
    assert "<video" not in page and 'href="#tour"' not in page

    video = tmp_path / "tour.webm"
    video.write_bytes(WEBM)
    call_command("site_video", "put", str(video))
    page = client.get(reverse("public:home")).content.decode()
    assert "<video" in page and 'href="#tour"' in page and "platform/video/tour" in page

    from apps.platform.models import PlatformIdentity

    url = PlatformIdentity.objects.get().demo_video.url
    response = client.get(url)
    assert response.status_code == 200
    assert response["Content-Type"] == "video/webm"
    assert response["Content-Disposition"].startswith("inline")
    response.close()

    call_command("site_video", "remove")
    assert "<video" not in client.get(reverse("public:home")).content.decode()


def test_only_a_real_video_goes_on_the_website(db, tmp_path):
    fake = tmp_path / "tour.webm"
    fake.write_bytes(b"MZ not a video")
    with pytest.raises(CommandError):
        call_command("site_video", "put", str(fake))
    wrong = tmp_path / "tour.exe"
    wrong.write_bytes(WEBM)
    with pytest.raises(CommandError):
        call_command("site_video", "put", str(wrong))
