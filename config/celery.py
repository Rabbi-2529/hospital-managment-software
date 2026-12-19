"""Celery entry point.

Tasks that touch hospital data must receive a `tenant_id` and wrap their work in
`apps.core.tenancy.tenant_context(tenant)`. There is no ambient tenant in a worker.
"""

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

app = Celery("hms")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
