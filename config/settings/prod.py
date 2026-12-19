from .base import *  # noqa: F403

DEBUG = False

SECURE_SSL_REDIRECT = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
X_FRAME_OPTIONS = "DENY"
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"

# Wildcard subdomains per tenant: *.<BASE_DOMAIN>
ALLOWED_HOSTS = ALLOWED_HOSTS + [f".{BASE_DOMAIN}"]  # noqa: F405
# Hospitals' own domains (CNAME to us, verified in the console). Django cannot add hosts while
# running, so apps.tenants.hosts.HostCheckMiddleware checks HOST_PATTERNS and then those domains.
CUSTOM_DOMAINS_ENABLED = env.bool("CUSTOM_DOMAINS_ENABLED", default=False)  # noqa: F405
HOST_PATTERNS = list(ALLOWED_HOSTS)
if CUSTOM_DOMAINS_ENABLED:
    ALLOWED_HOSTS = ["*"]
CSRF_TRUSTED_ORIGINS = [f"https://*.{BASE_DOMAIN}"]  # noqa: F405

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,  # noqa: F405
    }
}

# --------------------------------------------------------------------------- Phase 23/24
# nginx serves an upload from this internal location once apps.core.media has said yes.
MEDIA_ACCEL_REDIRECT = env("MEDIA_ACCEL_REDIRECT", default="/protected-media/")  # noqa: F405
# "apps.core.uploads.clamd" to scan every upload with ClamAV; empty to skip.
UPLOAD_SCANNER = env("UPLOAD_SCANNER", default="")  # noqa: F405
CLAMD_HOST = env("CLAMD_HOST", default="127.0.0.1")  # noqa: F405
CLAMD_PORT = env.int("CLAMD_PORT", default=3310)  # noqa: F405
BACKUP_DIR = env("BACKUP_DIR", default="/var/backups/hms")  # noqa: F405
SECURE_REFERRER_POLICY = "same-origin"
SESSION_COOKIE_NAME = "hms_session"
CSRF_COOKIE_NAME = "hms_csrf"
# Ask the reverse proxy for the real client address; see apps.core.throttle.TRUSTED_PROXIES.
USE_X_FORWARDED_HOST = False

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO")},  # noqa: F405
    "loggers": {"django.security": {"handlers": ["console"], "level": "WARNING", "propagate": False}},
}
# The load balancer's and Docker's health probe asks over plain HTTP from inside.
SECURE_REDIRECT_EXEMPT = [r"^healthz$"]
