from .base import *  # noqa: F403

DEBUG = True
ALLOWED_HOSTS = ["*"]

# Keep dev fast and dependency-free.
STORAGES["staticfiles"]["BACKEND"] = "django.contrib.staticfiles.storage.StaticFilesStorage"  # noqa: F405
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
CELERY_TASK_ALWAYS_EAGER = True

INTERNAL_IPS = ["127.0.0.1"]
