"""Concrete tenant-owned models used only by the test suite.

This app has no migrations; the test runner creates its tables with run_syncdb. It
exists so the isolation tests exercise the real base classes without depending on any
business app that may not be built yet.
"""

from django.db import models

from apps.core.models import SoftDeleteMixin, TenantOwnedModel


class Note(TenantOwnedModel):
    title = models.CharField(max_length=100)

    def __str__(self):
        return self.title


class ArchivableNote(SoftDeleteMixin, TenantOwnedModel):
    title = models.CharField(max_length=100)
