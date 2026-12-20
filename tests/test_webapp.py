"""The site as an installable app, and what our phone and desktop apps ask of it."""

import json
import re
from pathlib import Path

from django.conf import settings
from django.urls import reverse

import pytest

from tests.test_portal import setting  # noqa: F401

pytestmark = pytest.mark.django_db
ROOT = Path(settings.BASE_DIR)
ANDROID = "Mozilla/5.0 (Linux; Android 15) Chrome/131 Mobile HMSApp/1 (staff; android)"
IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0) AppleWebKit Mobile HMSApp/1 (patient; ios)"


@pytest.mark.parametrize(
    "name, start, scope",
    [("webapp_manifest", "/dashboard/", "/"), ("webapp_portal_manifest", "/portal/", "/portal/")],
)
def test_each_app_has_a_manifest_with_icons_that_exist(client, name, start, scope):
    response = client.get(reverse(name))
    assert response.status_code == 200
    assert response["Content-Type"] == "application/manifest+json"
    body = json.loads(response.content)
    assert (body["start_url"], body["scope"], body["display"]) == (start, scope, "standalone")
    assert re.fullmatch(r"#[0-9a-f]{6}", body["theme_color"])
    sizes = {icon["sizes"] for icon in body["icons"]}
    assert {"192x192", "512x512"} <= sizes
    assert any(icon.get("purpose") == "maskable" for icon in body["icons"])
    for icon in body["icons"]:
        assert (ROOT / "static" / icon["src"].removeprefix(settings.STATIC_URL)).exists(), icon["src"]


def test_staff_pages_install_the_staff_app(client):
    page = client.get("/accounts/login/").content.decode()
    assert f'rel="manifest" href="{reverse("webapp_manifest")}"' in page
    assert "staff-apple-180.png" in page
    assert 'name="theme-color"' in page


def test_the_portal_installs_the_patient_app(client, setting):  # noqa: F811
    page = client.get(reverse("portal:sign_in", args=["alpha"])).content.decode()
    assert f'rel="manifest" href="{reverse("webapp_portal_manifest")}"' in page
    assert f'href="{reverse("webapp_manifest")}"' not in page
    assert "patient-apple-180.png" in page


def test_the_service_worker_may_look_after_the_whole_site(client):
    response = client.get(reverse("webapp_sw"))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/javascript")
    assert response["Service-Worker-Allowed"] == "/"
    assert "no-cache" in response["Cache-Control"] or "max-age=0" in response["Cache-Control"]


def test_the_service_worker_keeps_no_page_and_no_answer(client):
    """Only static files and the offline page: never a patient's record on a lost phone."""
    script = client.get(reverse("webapp_sw")).content.decode()
    kept = json.loads(re.search(r"const KEPT = (\[.*?\]);", script).group(1))
    assert kept and all(path.startswith(settings.STATIC_URL) for path in kept)
    assert script.count("cache.put(") == 1
    put = script.index("cache.put(")
    assert script.rfind("STATIC", 0, put) > script.rfind('request.mode === "navigate"', 0, put)


def test_the_offline_page_names_nobody(client, admin_a):
    client.force_login(admin_a)
    response = client.get(reverse("webapp_offline"))
    assert response.status_code == 200
    page = response.content.decode()
    assert admin_a.email not in page
    assert admin_a.get_full_name() not in page


def test_our_apps_can_tell_this_is_a_hospital_server(client):
    response = client.get(reverse("webapp_hello"))
    assert response["Access-Control-Allow-Origin"] == "*"
    body = response.json()
    assert body["app"] == "hms"
    assert (body["staff"], body["portal"]) == ("/dashboard/", "/portal/")


@pytest.mark.parametrize(
    "agent, start",
    [(ANDROID, "https://localhost/?change=1"), (IPHONE, "capacitor://localhost/?change=1")],
)
def test_use_another_server_goes_back_to_the_apps_first_page(client, agent, start):
    page = client.get(reverse("webapp_change_server"), HTTP_USER_AGENT=agent).content.decode()
    assert f'href="{start}"' in page


def test_in_a_browser_there_is_no_app_to_go_back_to(client):
    page = client.get(
        reverse("webapp_change_server"), HTTP_USER_AGENT="Mozilla/5.0 Firefox/130"
    ).content.decode()
    assert "localhost" not in page


def test_only_the_app_offers_another_server_on_the_sign_in_page(client):
    browser = client.get("/accounts/login/", HTTP_USER_AGENT="Mozilla/5.0 Firefox/130").content.decode()
    app = client.get("/accounts/login/", HTTP_USER_AGENT=ANDROID).content.decode()
    link = f'href="{reverse("webapp_change_server")}"'
    assert link not in browser
    assert link in app


def test_the_apps_start_page_and_native_setup_are_where_the_builds_look():
    clients = ROOT / "clients"
    for name in ("index.html", "start.js", "start.css", "error.html", "error.js"):
        assert (clients / "shared" / "start" / name).exists(), name
    config = json.loads((clients / "app.config.json").read_text(encoding="utf-8"))
    assert set(config["names"]) == {"staff", "patient"}
    for app in ("staff", "patient"):
        capacitor = json.loads(
            (clients / "mobile" / app / "capacitor.config.json").read_text(encoding="utf-8")
        )
        assert capacitor["server"]["errorPath"] == "error.html"
        assert f"HMSApp/1 ({app}; android)" == capacitor["android"]["appendUserAgent"]
        activity = (
            clients / "mobile" / app / "android" / "app" / "src" / "main" / "java" / "app" / "hms" / app
        )
        assert "HmsNative" in (activity / "MainActivity.java").read_text(encoding="utf-8")
