"""What makes the site an app: installable on a phone or a computer, and known to our own apps.

Two apps live on one server. Staff install the whole system (scope "/"); patients install the
portal (scope "/portal/"). Each has its own manifest, icon and colour.

The service worker keeps only what anyone may see: the stylesheet, the scripts, the icons and a
page that says the connection is gone. It never keeps a page or an answer from the server, so a
shared ward computer or a lost phone holds no patient's details from it.

The phone and desktop apps (clients/) open on a small page of their own that asks for the
server's address and checks it here, at /.well-known/hms-app.json, before going there.
"""

import hashlib
import json
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.templatetags.static import static
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.cache import cache_control, never_cache
from django.views.decorators.http import require_GET

from apps.branding.services import resolve_branding

#: Each app's colour: its icon tile and the bar a phone draws above it.
COLOURS = {"staff": "#0f766e", "patient": "#0369a1"}
#: Kept in step with the icons in static/icons (clients/tools/make_icons.py draws them).
ICONS = ("192", "512", "maskable-512")

#: What the service worker keeps. Static files only; nothing a person signed in to see.
KEPT = ("css/app.css", "js/app.js", *(f"icons/{app}-{size}.png" for app in COLOURS for size in ICONS))


def _name():
    return resolve_branding(tenant=None, user=None).site.site_name


def _manifest(request, app):
    staff = app == "staff"
    name = _name() if staff else _("%(name)s for patients") % {"name": _name()}
    icons = [
        {"src": static(f"icons/{app}-192.png"), "sizes": "192x192", "type": "image/png"},
        {"src": static(f"icons/{app}-512.png"), "sizes": "512x512", "type": "image/png"},
        {
            "src": static(f"icons/{app}-maskable-512.png"),
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "maskable",
        },
    ]
    body = {
        "id": "/" if staff else "/portal/",
        "name": name,
        "short_name": (_("Hospital") if staff else _("My hospital")),
        "description": (
            _("The hospital's own system: patients, clinics, wards, pharmacy, billing and staff.")
            if staff
            else _("Your appointments, reports, prescriptions and bills.")
        ),
        "start_url": reverse("core:dashboard") if staff else reverse("portal:root"),
        "scope": "/" if staff else "/portal/",
        "display": "standalone",
        "display_override": ["window-controls-overlay", "standalone"],
        "orientation": "any",
        "background_color": "#ffffff",
        "theme_color": COLOURS[app],
        "lang": request.LANGUAGE_CODE,
        "dir": "ltr",
        "categories": ["medical", "business"] if staff else ["medical", "health"],
        "icons": icons,
    }
    if staff:
        body["shortcuts"] = [
            {"name": _("Register a patient"), "url": reverse("patients:add")},
            {"name": _("Patients"), "url": reverse("patients:list")},
            {"name": _("Book an appointment"), "url": reverse("appointments:book")},
        ]
    response = HttpResponse(
        json.dumps(body, ensure_ascii=False, indent=2), content_type="application/manifest+json"
    )
    response["Cache-Control"] = "public, max-age=3600"
    return response


@require_GET
def staff_manifest(request):
    return _manifest(request, "staff")


@require_GET
def patient_manifest(request):
    return _manifest(request, "patient")


@lru_cache(maxsize=1)
def _version():
    """Changes whenever a file the worker keeps changes, so phones fetch the new one."""
    digest = hashlib.sha256()
    for name in KEPT:
        for root in [*settings.STATICFILES_DIRS, settings.STATIC_ROOT]:
            path = Path(root) / name
            if path.exists():
                digest.update(path.read_bytes())
                break
    return digest.hexdigest()[:12]


@require_GET
@never_cache
def service_worker(request):
    response = render(
        request,
        "core/sw.js",
        {
            "version": _version() if not settings.DEBUG else _version.__wrapped__(),
            "offline_url": reverse("webapp_offline"),
            "kept": json.dumps([static(name) for name in KEPT]),
            "static_url": settings.STATIC_URL,
        },
        content_type="text/javascript; charset=utf-8",
    )
    # Served from /, it may look after every page on the site.
    response["Service-Worker-Allowed"] = "/"
    return response


@require_GET
@cache_control(public=True, max_age=3600)
def offline(request):
    """Kept by the service worker and shown when a page cannot be reached. Nobody's data."""
    return render(request, "core/offline.html")


@require_GET
@never_cache
def hello(request):
    """Tells our phone and desktop apps that this is a hospital server, and where to go.

    Open to any origin: the apps start from a page of their own (https://localhost,
    capacitor://localhost or a file) and ask before they go. It says nothing private.
    """
    response = JsonResponse(
        {
            "app": "hms",
            "version": 1,
            "name": _name(),
            "staff": reverse("core:dashboard"),
            "portal": reverse("portal:root"),
        }
    )
    response["Access-Control-Allow-Origin"] = "*"
    return response


PLATFORMS = {"android": "https://localhost/", "ios": "capacitor://localhost/"}


@require_GET
@never_cache
def change_server(request):
    """Back to the app's own first page, to give another address.

    The desktop app catches this address itself. On a phone the page goes back to the app's
    built-in start page; in a browser there is no app to go back to, so it says so.
    """
    agent = request.headers.get("User-Agent", "")
    start = next((url for platform, url in PLATFORMS.items() if f"; {platform})" in agent), "")
    return render(request, "core/change_server.html", {"start": f"{start}?change=1" if start else ""})
