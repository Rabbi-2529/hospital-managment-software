"""Tenant-partitioned upload paths.

Everything a hospital uploads lands under `media/t/<tenant_slug>/...` so one hospital's
files cannot collide with -- or be guessed from -- another's.

Implemented as a deconstructible class rather than a closure because Django's migration
writer has to be able to serialise `upload_to`.
"""

import os
import uuid

from django.conf import settings
from django.utils.deconstruct import deconstructible
from django.utils.text import slugify

from .tenancy import get_current_tenant


@deconstructible
class TenantUploadTo:
    """Usage: `logo = models.ImageField(upload_to=tenant_upload_to("branding"))`."""

    def __init__(self, subdir):
        self.subdir = subdir

    def __call__(self, instance, filename):
        tenant = getattr(instance, "tenant", None) or get_current_tenant()
        slug = getattr(tenant, "slug", None) or "_shared"
        base, ext = os.path.splitext(filename)
        safe = f"{slugify(base)[:40] or 'file'}-{uuid.uuid4().hex[:8]}{ext.lower()}"
        return f"{settings.TENANT_MEDIA_PREFIX}/{slug}/{self.subdir}/{safe}"

    def __eq__(self, other):
        return isinstance(other, TenantUploadTo) and self.subdir == other.subdir

    def __hash__(self):
        return hash((type(self).__name__, self.subdir))


#: Kept as a lowercase name so call sites read like a function call.
tenant_upload_to = TenantUploadTo
