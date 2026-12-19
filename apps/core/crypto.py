"""Sensitive values kept encrypted in the database: national IDs, bank accounts, gateway secrets.

`EncryptedCharField` stores `fernet:<token>` and hands back the plain text when the row is read,
so code that reads or writes the field does not change. What does change is searching: the
same text encrypts differently every time, so a field that has to be found by its value gets a
fingerprint column next to it (`digest_field`), an HMAC of the normalised text, and lookups use
that: `Patient.objects.filter(nid_digest=digest(term))`.

Keys:

* `FIELD_ENCRYPTION_KEYS`: Fernet keys, newest first. The first encrypts; every one of them
  decrypts, so a new key can be put in front and `manage.py rotate_field_keys` run at leisure.
* `FIELD_DIGEST_KEY`: the key for fingerprints. Changing it means running `rotate_field_keys`,
  which works the fingerprints out again.

Both default to keys derived from `SECRET_KEY`, which is fine for development and wrong for
production: changing `SECRET_KEY` would then make every encrypted value unreadable. A deploy
check (`hms.W001`) says so.

Keep the keys out of the database backups and store them apart: a backup and its key together
are the data in the clear.
"""

import base64
import hashlib
import hmac
from functools import lru_cache

from django import forms
from django.conf import settings
from django.core import checks
from django.core.exceptions import ImproperlyConfigured
from django.core.signals import setting_changed
from django.core.validators import MaxLengthValidator
from django.db import models
from django.db.models.signals import pre_save
from django.dispatch import receiver

PREFIX = "fernet:"


class DecryptionError(ImproperlyConfigured):
    pass


def _derived(info):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"hms-fields", info=info).derive(
        settings.SECRET_KEY.encode()
    )
    return base64.urlsafe_b64encode(raw)


@lru_cache(maxsize=1)
def _fernet():
    from cryptography.fernet import Fernet, MultiFernet

    keys = [k for k in getattr(settings, "FIELD_ENCRYPTION_KEYS", None) or [] if k]
    if not keys:
        keys = [_derived(b"hms-field-encryption")]
    try:
        return MultiFernet([Fernet(k if isinstance(k, bytes) else k.encode()) for k in keys])
    except ValueError as exc:
        raise ImproperlyConfigured(
            "FIELD_ENCRYPTION_KEYS holds a key that is not a Fernet key. Make one with: "
            'python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
        ) from exc


@lru_cache(maxsize=1)
def _digest_key():
    key = getattr(settings, "FIELD_DIGEST_KEY", "") or ""
    return key.encode() if key else _derived(b"hms-field-digest")


@receiver(setting_changed)
def _forget_keys(setting, **kwargs):
    if setting in ("FIELD_ENCRYPTION_KEYS", "FIELD_DIGEST_KEY", "SECRET_KEY"):
        _fernet.cache_clear()
        _digest_key.cache_clear()


def is_encrypted(value):
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt(text):
    """`fernet:<token>`. Empty stays empty, and what is already encrypted is left as it is."""
    if text is None or text == "" or is_encrypted(text):
        return text
    return PREFIX + _fernet().encrypt(str(text).encode()).decode()


def decrypt(value):
    """The plain text. A value written before encryption came in is handed back as it is."""
    if not is_encrypted(value):
        return value
    from cryptography.fernet import InvalidToken

    try:
        return _fernet().decrypt(value[len(PREFIX) :].encode()).decode()
    except InvalidToken as exc:
        raise DecryptionError(
            "An encrypted value cannot be read with the keys in FIELD_ENCRYPTION_KEYS. "
            "Put the key it was written with back in the list (after the new one)."
        ) from exc


def reencrypt(value):
    """The same text, encrypted with the first key."""
    plain = decrypt(value)
    return encrypt(plain) if plain else plain


def digest(text):
    """A fingerprint to find a value by: the same text (any case, any spaces around) gives the same one."""
    plain = (decrypt(text) or "").strip().lower()
    if not plain:
        return ""
    return hmac.new(_digest_key(), plain.encode(), hashlib.sha256).hexdigest()


class EncryptedCharField(models.TextField):
    """A short text kept encrypted. `max_length` limits the plain text, not the stored token."""

    description = "Text kept encrypted"

    def __init__(self, *args, digest_field=None, **kwargs):
        self.digest_field = digest_field
        super().__init__(*args, **kwargs)
        if self.max_length:
            self.validators.append(MaxLengthValidator(self.max_length))

    def deconstruct(self):
        name, path, args, kwargs = super().deconstruct()
        if self.digest_field:
            kwargs["digest_field"] = self.digest_field
        return name, path, args, kwargs

    def from_db_value(self, value, expression, connection):
        return decrypt(value)

    def to_python(self, value):
        return decrypt(super().to_python(value))

    def get_prep_value(self, value):
        return encrypt(super().get_prep_value(value))

    def formfield(self, **kwargs):
        defaults = {"max_length": self.max_length, "widget": forms.TextInput}
        defaults.update(kwargs)
        return models.Field.formfield(self, **defaults)

    def contribute_to_class(self, cls, name, *args, **kwargs):
        super().contribute_to_class(cls, name, *args, **kwargs)
        if self.digest_field and not cls._meta.abstract:
            field_name, target = name, self.digest_field

            def fill(sender, instance, **_kwargs):
                setattr(instance, target, digest(getattr(instance, field_name, "")))

            pre_save.connect(fill, sender=cls, weak=False, dispatch_uid=f"digest-{cls._meta.label}-{name}")


def encrypted_fields(model):
    return [f for f in model._meta.concrete_fields if isinstance(f, EncryptedCharField)]


def encrypted_models():
    from django.apps import apps

    return [(m, encrypted_fields(m)) for m in apps.get_models() if encrypted_fields(m)]


def rewrite(model, fields, how=encrypt):
    """Write every row's `fields` again through `how`, filling fingerprints. No signals, no audit.

    Used by the migrations (legacy plain text in, tokens out; `how=decrypt` to go back) and by
    `rotate_field_keys` (`how=reencrypt`). Works on a migration's historical model too, whose
    fields are plain text columns: the values are passed through `how` here, not by the field.
    """
    names = [f.attname if hasattr(f, "attname") else f for f in fields]
    digests = {
        f.attname: f.digest_field
        for f in model._meta.concrete_fields
        if f.attname in names and getattr(f, "digest_field", None)
    }
    changed = 0
    for row in list(model._base_manager.values("pk", *names)):
        update = {}
        for name in names:
            raw = row[name]
            # The field's from_db_value has already decrypted it, if the model knows the field.
            new = how(raw) if raw else raw
            update[name] = new
            if name in digests:
                update[digests[name]] = digest(raw)
        # Write the token as it is: bypass the field's own encryption by using a raw update value.
        model._base_manager.filter(pk=row["pk"]).update(**{k: models.Value(v) for k, v in update.items()})
        changed += 1
    return changed


@checks.register(checks.Tags.security, deploy=True)
def keys_are_set(app_configs, **kwargs):
    missing = [
        name for name in ("FIELD_ENCRYPTION_KEYS", "FIELD_DIGEST_KEY") if not getattr(settings, name, None)
    ]
    if missing and not settings.DEBUG:
        return [
            checks.Warning(
                f"{' and '.join(missing)} not set: encrypted fields use keys derived from SECRET_KEY, "
                "so changing SECRET_KEY would make them unreadable.",
                hint="Set them in the environment and keep a copy apart from the backups (docs/DEPLOY.md).",
                id="hms.W001",
            )
        ]
    return []
