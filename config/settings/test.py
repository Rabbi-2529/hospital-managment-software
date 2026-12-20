from .base import *  # noqa: F403

DEBUG = False
SECRET_KEY = "test-key-not-secret"

# A throwaway app holding concrete tenant-owned models for the isolation tests.
# It has its own migration so its tables come after the ones they point to
# (PostgreSQL insists; sqlite would not notice).
INSTALLED_APPS = INSTALLED_APPS + ["tests.testapp"]  # noqa: F405

DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:", "ATOMIC_REQUESTS": True}}
# Production runs on PostgreSQL, which is stricter than sqlite (row locks, for one).
# TEST_DATABASE_URL=postgres://... runs the same suite there.
if env.str("TEST_DATABASE_URL", default=""):  # noqa: F405
    DATABASES = {"default": env.db("TEST_DATABASE_URL")}  # noqa: F405
    DATABASES["default"]["ATOMIC_REQUESTS"] = True

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
CELERY_TASK_ALWAYS_EAGER = True
CACHES = {"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}}
STORAGES["staticfiles"]["BACKEND"] = "django.contrib.staticfiles.storage.StaticFilesStorage"  # noqa: F405
MIDDLEWARE = [m for m in MIDDLEWARE if "whitenoise" not in m]  # noqa: F405
LOGGING["root"]["handlers"] = ["console"]  # noqa: F405
LOGGING["loggers"]["apps"]["handlers"] = ["console"]  # noqa: F405
EVENTS_RAISE = True
# A posting rule that does not balance fails the test rather than being logged.
BOOKS_STRICT = True
AUDIT_STRICT = True
# Licences are tested where they are switched on (tests/test_licensing.py).
LICENCE_REQUIRED = False
LICENCE_KEY = ""
