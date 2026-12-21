"""Uploaded files, handed out only to whom they belong.

A hospital's files sit under `t/<slug>/<kind>/`. Its logos and its doctors' photos are shown on
pages nobody has signed in to (the sign-in page, the portal's list of doctors), so they are
open to all. Everything else (patients' papers, scans, consent forms, staff documents) goes
only to somebody signed in to that hospital, or to the platform's own staff.

Behind nginx, set `MEDIA_ACCEL_REDIRECT` and nginx sends the file from an internal location
once this view has said yes; without it, Django sends it.
"""

import mimetypes
import posixpath
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse
from django.views.decorators.http import require_GET

OPEN_TO_ALL = ("branding", "doctors")
#: Shown in the browser; anything else is downloaded, never rendered on this site.
INLINE = {"image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf", "video/webm", "video/mp4"}


def _owner_slug(path):
    """The hospital a file belongs to, and what kind of file it is."""
    parts = path.split("/")
    if len(parts) >= 3 and parts[0] == settings.TENANT_MEDIA_PREFIX:
        return parts[1], parts[2]
    if path.startswith("emr/attachments/"):
        # Written before every upload went under its hospital's folder.
        from apps.emr.models import ConsultationAttachment

        found = ConsultationAttachment._base_manager.filter(file=path).select_related("tenant").first()
        return (found.tenant.slug if found else None), "consultations"
    return None, ""


#: The system's own logo (the console's "System name & logo"): on the sign-in page, so open to all.
#: The apps (the console's "Apps to download"): staff download them, and patients are sent the
#: patient app's link. Nothing in an app is secret; every one asks for the server and a sign-in.
#: The website's tour video, played by anyone who opens the public home page.
PLATFORM_OPEN = ("platform/branding/", "platform/apps/", "platform/video/")
#: So a phone offers to install the Android app instead of only saving a file.
mimetypes.add_type("application/vnd.android.package-archive", ".apk")
mimetypes.add_type("video/webm", ".webm")
mimetypes.add_type("video/mp4", ".mp4")


def may_have(request, path):
    if path.startswith(PLATFORM_OPEN):
        return True
    slug, kind = _owner_slug(path)
    if slug is None:
        return False
    if kind in OPEN_TO_ALL:
        return True
    user = request.user
    if not user.is_authenticated:
        return False
    if user.is_platform_staff:
        return True
    tenant = getattr(request, "tenant", None)
    return tenant is not None and tenant.slug == slug


@require_GET
def serve(request, path):
    path = posixpath.normpath(path).lstrip("/")
    if path.startswith("..") or "\\" in path or not may_have(request, path):
        raise Http404
    kind = mimetypes.guess_type(path)[0] or "application/octet-stream"
    disposition = "inline" if kind in INLINE else "attachment"
    accel = getattr(settings, "MEDIA_ACCEL_REDIRECT", "")
    if accel:
        response = HttpResponse(content_type=kind)
        response["X-Accel-Redirect"] = f"{accel.rstrip('/')}/{path}"
    else:
        full = (Path(settings.MEDIA_ROOT) / path).resolve()
        if not str(full).startswith(str(Path(settings.MEDIA_ROOT).resolve())) or not full.is_file():
            raise Http404
        response = FileResponse(full.open("rb"), content_type=kind)
    response["Content-Disposition"] = f'{disposition}; filename="{Path(path).name}"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, max-age=3600"
    return response
