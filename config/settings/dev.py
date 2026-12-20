from .base import *  # noqa: F403

DEBUG = True
ALLOWED_HOSTS = ["*"]

# Keep dev fast and dependency-free.
STORAGES["staticfiles"]["BACKEND"] = "django.contrib.staticfiles.storage.StaticFilesStorage"  # noqa: F405
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
CELERY_TASK_ALWAYS_EAGER = True
# A developer's copy runs unlicensed unless LICENCE_REQUIRED=true is in .env.
LICENCE_REQUIRED = env.bool("LICENCE_REQUIRED", default=False)  # noqa: F405

INTERNAL_IPS = ["127.0.0.1"]
