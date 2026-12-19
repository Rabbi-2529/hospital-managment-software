"""What an uploaded file really is, and whether it may be kept.

`identify` reads a file's first bytes instead of believing its name: the services that take
scans, signed forms and staff papers call it. `check_image` and `check_document` are model
validators on every file field, so any form that saves a file runs them too: the size, what
is inside, and a virus scan when `UPLOAD_SCANNER` names one (`clamd` below speaks to ClamAV).
"""

import os
import socket
import struct

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.module_loading import import_string
from django.utils.translation import gettext_lazy as _

MAX_FILE_BYTES = 200 * 1024 * 1024

IMAGE_TYPES = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "BMP": ".bmp", "TIFF": ".tif"}


def identify(upload):
    """What an uploaded file really is, read from its contents.



    The extension is what somebody typed and the content type is what their browser

    guessed. An HTML page called `chest.jpg` would pass both, and then run as a page

    on the hospital's own domain for whoever opened it.

    """

    upload.seek(0)

    head = upload.read(132)

    upload.seek(0)

    if len(head) == 132 and head[128:132] == b"DICM":

        return "dicom", ".dcm"

    if head.startswith(b"%PDF-"):

        return "document", ".pdf"

    from PIL import Image

    try:

        with Image.open(upload) as image:

            extension = IMAGE_TYPES.get(image.format)

            image.verify()

    except Exception:  # Pillow raises a different class for every way a file is broken

        extension = None

    finally:

        upload.seek(0)

    if extension is None:

        raise ValidationError(
            _("%(name)s is not a picture, a DICOM file or a PDF.") % {"name": getattr(upload, "name", "")}
        )

    return "image", extension


# --------------------------------------------------------------------------- validators

#: Office files and plain text are kept too, as downloads: they are never shown on the site.
OFFICE = {
    ".doc": b"\xd0\xcf\x11\xe0",
    ".xls": b"\xd0\xcf\x11\xe0",
    ".docx": b"PK\x03\x04",
    ".xlsx": b"PK\x03\x04",
}
TEXT = {".txt", ".csv"}
#: A page or a program, whatever the name says.
DANGEROUS = (b"<script", b"<html", b"<!doctype html", b"<svg", b"<?php")


def _new(upload):
    """The file that was just uploaded, or None when the field holds one already stored."""
    if not upload or getattr(upload, "_committed", False):
        return None
    return upload


def _head(upload, n=2048):
    upload.seek(0)
    head = upload.read(n)
    upload.seek(0)
    return head if isinstance(head, bytes) else head.encode()


def _size_and_scan(upload):
    limit = getattr(settings, "UPLOAD_MAX_MB", 25)
    if upload.size and upload.size > limit * 1024 * 1024:
        raise ValidationError(_("The file is bigger than %(n)s MB.") % {"n": limit}, code="file_size")
    scanner = getattr(settings, "UPLOAD_SCANNER", "")
    if scanner:
        import_string(scanner)(upload)


def check_image(upload):
    upload = _new(upload)
    if upload is None:
        return
    _size_and_scan(upload)
    kind, _extension = identify(upload)
    if kind != "image":
        raise ValidationError(_("This has to be a picture."), code="file_kind")


def check_document(upload):
    upload = _new(upload)
    if upload is None:
        return
    _size_and_scan(upload)
    ext = os.path.splitext(getattr(upload, "name", "") or "")[1].lower()
    head = _head(upload)
    if ext in OFFICE:
        if not head.startswith(OFFICE[ext]):
            raise ValidationError(_("The file is not the kind its name says."), code="file_content")
        return
    if ext in TEXT:
        if any(mark in head.lower() for mark in DANGEROUS):
            raise ValidationError(_("The file is not the kind its name says."), code="file_content")
        return
    identify(upload)


# ------------------------------------------------------------------------------ ClamAV


def clamd(upload):
    """Send the file to clamd (`CLAMD_HOST`, `CLAMD_PORT`); refuse it if anything is found.

    If the scanner cannot be reached the file is refused as well: a hospital that turned
    scanning on wants nothing unscanned kept.
    """
    host, port = getattr(settings, "CLAMD_HOST", "127.0.0.1"), getattr(settings, "CLAMD_PORT", 3310)
    try:
        with socket.create_connection((host, port), timeout=30) as conn:
            conn.sendall(b"zINSTREAM\0")
            upload.seek(0)
            for chunk in iter(lambda: upload.read(64 * 1024), b""):
                conn.sendall(struct.pack("!L", len(chunk)) + chunk)
            conn.sendall(struct.pack("!L", 0))
            answer = conn.recv(4096).strip(b"\0").decode(errors="replace")
        upload.seek(0)
    except OSError as exc:
        raise ValidationError(
            _("The virus scanner did not answer. Try again in a moment."), code="scan"
        ) from exc
    if not answer.endswith("OK"):
        raise ValidationError(_("The file did not pass the virus scan."), code="infected")
