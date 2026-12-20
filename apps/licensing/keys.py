"""Licence keys: what one says, and proof that we issued it.

A key is three parts joined by dots::

    HMS1.<payload>.<signature>

The payload is JSON (base64url) naming who the copy is licensed to, until when, which
modules and how many hospitals, branches and staff accounts. The signature is Ed25519 over
the payload, made with a private key that only the vendor holds
(`manage.py issue_licence`). A copy checks it against the public keys in `vendor.pub`, with
no network: a hospital with no internet keeps working.

What a signature cannot do is take a key back. A key that leaks works until its `expires`
date, so keys are issued for a year or less and renewed.
"""

import base64
import binascii
import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from django.utils.translation import gettext_noop as N_

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

PREFIX = "HMS1"
VENDOR_KEYS = Path(__file__).with_name("vendor.pub")

#: The limits a key carries. 0 means no limit.
LIMITS = ("hospitals", "branches", "users")


class BadKey(ValueError):
    """Not a key we issued, or not a key at all."""


@dataclass(frozen=True)
class Licence:
    id: str
    licensee: str
    issued: date
    expires: date
    #: Module keys from apps.subscriptions.features, or None for every module.
    modules: tuple | None
    limits: dict = field(default_factory=dict)
    note: str = ""

    def allows_module(self, key):
        return self.modules is None or key in self.modules

    def limit(self, name):
        return int(self.limits.get(name) or 0)


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text):
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise BadKey(N_("This is not a licence key.")) from exc


def public_keys():
    """The vendor's public keys, one base64 line each; '#' starts a comment."""
    if not VENDOR_KEYS.exists():
        return []
    keys = []
    for line in VENDOR_KEYS.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            keys.append(Ed25519PublicKey.from_public_bytes(_unb64(line)))
    return keys


def public_line(private_key):
    raw = private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return _b64(raw)


def load_private(path):
    key = serialization.load_pem_private_key(Path(path).read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise BadKey("That file is not an Ed25519 signing key.")
    return key


def new_private():
    return Ed25519PrivateKey.generate()


def private_pem(private_key):
    return private_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


def sign(private_key, *, id, licensee, issued, expires, modules=None, limits=None, note=""):
    payload = {
        "id": id,
        "licensee": licensee,
        "issued": issued.isoformat(),
        "expires": expires.isoformat(),
        "modules": sorted(modules) if modules is not None else None,
        "limits": {name: int((limits or {}).get(name) or 0) for name in LIMITS},
        "note": note,
    }
    body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = _b64(private_key.sign(f"{PREFIX}.{body}".encode("ascii")))
    return f"{PREFIX}.{body}.{signature}"


def read(text, keys=None):
    """The licence a key carries, or BadKey. Spaces and line breaks in a pasted key are fine."""
    text = "".join((text or "").split())
    parts = text.split(".")
    if len(parts) != 3 or parts[0] != PREFIX:
        raise BadKey(N_("This is not a licence key."))
    keys = public_keys() if keys is None else keys
    if not keys:
        raise BadKey(N_("This copy has no vendor key to check licences with."))
    signed = f"{parts[0]}.{parts[1]}".encode("ascii")
    signature = _unb64(parts[2])
    for key in keys:
        try:
            key.verify(signature, signed)
            break
        except InvalidSignature:
            continue
    else:
        raise BadKey(N_("This key was not issued for this software, or it has been changed."))
    try:
        data = json.loads(_unb64(parts[1]))
        modules = data.get("modules")
        return Licence(
            id=str(data["id"]),
            licensee=str(data["licensee"]),
            issued=date.fromisoformat(data["issued"]),
            expires=date.fromisoformat(data["expires"]),
            modules=tuple(modules) if modules is not None else None,
            limits={name: int(data.get("limits", {}).get(name) or 0) for name in LIMITS},
            note=str(data.get("note") or ""),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise BadKey(N_("This key is damaged.")) from exc
