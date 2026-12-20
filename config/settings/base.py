"""Settings shared by every environment.

Environment-specific modules (dev / prod / test) import * from here and override.
"""

from datetime import timedelta
from pathlib import Path

import environ
from celery.schedules import crontab

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env(
    DEBUG=(bool, False),
    ALLOWED_HOSTS=(list, ["localhost", "127.0.0.1"]),
    TIME_ZONE=(str, "Asia/Dhaka"),
    SUBSCRIPTION_GRACE_DAYS=(int, 7),
    BASE_DOMAIN=(str, "localhost"),
    TENANT_SUBDOMAINS_ENABLED=(bool, False),
    CELERY_TASK_ALWAYS_EAGER=(bool, False),
    REDIS_URL=(str, "redis://127.0.0.1:6379/0"),
)
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("SECRET_KEY", default="insecure-dev-key-override-in-env")
DEBUG = env("DEBUG")
ALLOWED_HOSTS = env("ALLOWED_HOSTS")

# --------------------------------------------------------------------------- apps
DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
]

# Every app we write. Keep this list and TENANCY_EXEMPT_MODELS in step: any concrete
# model in a LOCAL_APP that is not tenant-owned must be listed as exempt, or the
# tests/test_tenant_coverage.py guard fails the build.
LOCAL_APPS = [
    "apps.core",
    "apps.tenants",
    "apps.subscriptions",
    "apps.branding",
    "apps.accounts",
    "apps.platform",
    "apps.licensing",
    "apps.public",
    "apps.masters",
    "apps.catalog",
    "apps.patients",
    "apps.staff",
    "apps.appointments",
    "apps.emr",
    "apps.lab",
    "apps.radiology",
    "apps.ipd",
    "apps.pharmacy",
    "apps.theatre",
    "apps.emergency",
    "apps.inventory",
    "apps.billing",
    "apps.bloodbank",
    "apps.ambulance",
    "apps.hrm",
    "apps.accounting",
    "apps.audit",
    "apps.notifications",
    "apps.reports",
    "apps.portal",
    "apps.api",
]

THIRD_PARTY_APPS = [
    "crispy_forms",
    "crispy_bootstrap5",
    "rest_framework",
    "django_filters",
    "drf_spectacular",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

# --------------------------------------------------------------------------- middleware
MIDDLEWARE = [
    # Answers only to our own hostnames and verified custom domains (CUSTOM_DOMAINS_ENABLED).
    "apps.tenants.hosts.HostCheckMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # Content-Security-Policy, Permissions-Policy and Referrer-Policy on every response.
    "apps.core.security.SecurityHeadersMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Must come after AuthenticationMiddleware: it reads request.user.tenant.
    "apps.core.middleware.TenantMiddleware",
    # Replaces request.tenant while platform staff are viewing a hospital. Must sit
    # after TenantMiddleware and before anything that reads request.tenant.
    "apps.platform.middleware.ImpersonationMiddleware",
    # Shows people the UI in their own language, else their hospital's default.
    "apps.core.middleware.UserLanguageMiddleware",
    # Decides what an expired or suspended hospital may still do. After TenantMiddleware,
    # which is what puts request.tenant there.
    "apps.masters.branch.BranchMiddleware",
    # Remembers who is asking, for the audit trail of whatever this request changes.
    "apps.audit.capture.AuditMiddleware",
    "apps.subscriptions.middleware.SubscriptionGateMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    # Signs out a session left unused for SESSION_IDLE_MINUTES. After messages, to say why.
    "apps.core.security.IdleTimeoutMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                # LANGUAGE_CODE on every page: <html lang>, and which calendar words to load.
                "django.template.context_processors.i18n",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.branding.context_processors.branding",
                "apps.core.navigation.navigation",
                "apps.subscriptions.context_processors.subscription",
                "apps.masters.branch.branch_context",
                "apps.platform.context_processors.impersonation",
                "apps.notifications.context_processors.bell",
            ],
            "builtins": ["apps.branding.templatetags.branding_tags"],
        },
    },
]

# --------------------------------------------------------------------------- database
# One URL drives every environment: sqlite in dev, postgres or mysql in production.
DATABASES = {"default": env.db("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}")}
DATABASES["default"]["ATOMIC_REQUESTS"] = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --------------------------------------------------------------------------- auth
AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "accounts:login"
# core:home is the router that works out whether this person belongs in a hospital
# dashboard or in the platform console. "/" is the public marketing page.
LOGIN_REDIRECT_URL = "/home/"
LOGOUT_REDIRECT_URL = "/"

# ModelBackend authenticates and grants superuser/group permissions; RolePermissionBackend
# adds whatever the hospital's own roles grant.
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "apps.accounts.backends.RolePermissionBackend",
]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SESSION_EXPIRE_AT_BROWSER_CLOSE = False
SESSION_COOKIE_AGE = 60 * 60 * 10  # 10 hours -- a long hospital shift
#: A session nobody has used for this long is signed out: a ward computer left open.
SESSION_IDLE_MINUTES = env.int("SESSION_IDLE_MINUTES", default=30)
#: Content-Security-Policy. Report-only lets a new deployment watch what it would block first.
CSP_ENABLED = env.bool("CSP_ENABLED", default=True)
CSP_REPORT_ONLY = env.bool("CSP_REPORT_ONLY", default=False)
CSP_EXTRA_SOURCES = env.list("CSP_EXTRA_SOURCES", default=[])

# --------------------------------------------------------------------------- tenancy
# Models in LOCAL_APPS that are legitimately NOT tenant-owned, as "app_label.ModelName".
# Anything added here is a deliberate, reviewed exception -- it is data shared across
# every hospital on the installation, or the tenancy spine itself.
#: How long a self-serve trial runs when the visitor picked no plan and no plan
#: catalogue is on file. A plan's own `trial_days` wins whenever there is one.
SIGNUP_TRIAL_DAYS = env.int("SIGNUP_TRIAL_DAYS", default=14)

# Licence keys (apps/licensing). Every copy needs one in force to record anything; a key
# is installed from the console (Licence) or given here. LICENCE_KEY wins over an installed one.
LICENCE_REQUIRED = env.bool("LICENCE_REQUIRED", default=True)
LICENCE_KEY = env.str("LICENCE_KEY", default="")
LICENCE_GRACE_DAYS = env.int("LICENCE_GRACE_DAYS", default=14)

#: How appointment reminders leave the building. Empty sends them the way every other message
#: goes, through the gateways the hospital has set up, and says so on the reminder when there
#: is none. Name a class with a `send(reminder)` method to do something else.
REMINDER_BACKEND = env("REMINDER_BACKEND", default="")

TENANCY_EXEMPT_MODELS = {
    "tenants.Tenant",  # the tenant itself
    "accounts.User",  # carries the tenant FK; platform staff have none
    # The copy's licence key: one for the whole installation, every hospital on it.
    "licensing.InstalledLicence",
    # Records sign-in attempts for platform staff (no hospital) and for addresses that
    # match no user at all, so it cannot require a tenant. Hospital-facing views must
    # call LoginActivity.for_tenant(); tests/test_tenant_coverage.py enforces that.
    "accounts.LoginActivity",
    # The audit trail: the platform's own changes belong to no hospital. Hospital-facing
    # views go through AuditEntry.for_tenant(), like sign-in activity.
    "audit.AuditEntry",
    # DGDA's medicine register: one list for every hospital and shop, adopted from.
    "catalog.CatalogMedicine",
    # The price list is one catalogue for the whole installation, not a hospital's data.
    "subscriptions.Plan",
    # Read to work out which hospital a hostname belongs to, before any tenant is
    # active. A scoped manager would return nothing and every lookup would fail.
    "tenants.TenantDomain",
    # Platform-wide announcements, written by the platform team and shown to many
    # hospitals at once; targeting is an explicit M2M, not row ownership.
    "platform.Announcement",
    # The system's own name and logo, shown before any hospital is known.
    "platform.PlatformIdentity",
    "platform.AppDownload",
    # Signup and demo requests exist before any hospital does.
    "public.SignupRequest",
    "public.DemoRequest",
    # ICD-10 is a published international standard: identical for every hospital, tens
    # of thousands of rows, imported once by the platform. A copy per tenant would be
    # the same data multiplied by the number of customers.
    "masters.Diagnosis",
}

#: Shown before a hospital is known: the sign-in page and the platform console.
PLATFORM_SITE_NAME = env("PLATFORM_SITE_NAME", default="Hospital Management System")

BASE_DOMAIN = env("BASE_DOMAIN")
TENANT_SUBDOMAINS_ENABLED = env("TENANT_SUBDOMAINS_ENABLED")
SUBSCRIPTION_GRACE_DAYS = env("SUBSCRIPTION_GRACE_DAYS")

# --------------------------------------------------------------------------- i18n
LANGUAGE_CODE = "en"
# Each in its own language, as the switcher shows them.
LANGUAGES = [("en", "English"), ("bn", "বাংলা")]
LOCALE_PATHS = [BASE_DIR / "locale"]
TIME_ZONE = env("TIME_ZONE")
USE_I18N = True
USE_TZ = True
FORMAT_MODULE_PATH = ["config.formats"]

# --------------------------------------------------------------------------- static & media
STATIC_URL = "static/"
# Outside the code on a server (/srv/hms/staticfiles), so a new release does not lose them.
STATIC_ROOT = Path(env.str("STATIC_ROOT", default=str(BASE_DIR / "staticfiles")))
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_URL = "media/"
# Uploads live outside the code too (/srv/hms/media, where nginx sends them from).
MEDIA_ROOT = Path(env.str("MEDIA_ROOT", default=str(BASE_DIR / "media")))
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# Uploaded files are written under media/t/<tenant_slug>/... by apps.core.storage, and
# served through a permission-checking view -- never a guessable public URL.
TENANT_MEDIA_PREFIX = "t"

FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024
DATA_UPLOAD_MAX_NUMBER_FIELDS = 2000
#: The biggest file anybody may upload (apps.core.uploads).
UPLOAD_MAX_MB = env.int("UPLOAD_MAX_MB", default=25)
#: Fernet keys for encrypted fields (apps.core.crypto), newest first: the first encrypts, all decrypt.
#: Empty means a key derived from SECRET_KEY, for development only.
FIELD_ENCRYPTION_KEYS = env.list("FIELD_ENCRYPTION_KEYS", default=[])
#: The key for fingerprints of encrypted values that have to be searched (a patient's national ID).
FIELD_DIGEST_KEY = env("FIELD_DIGEST_KEY", default="")
#: A function given each upload that raises when it is infected; "apps.core.uploads.clamd" for ClamAV.
UPLOAD_SCANNER = env("UPLOAD_SCANNER", default="")
#: Where backup_db writes, and restore_drill reads.
BACKUP_DIR = env("BACKUP_DIR", default=str(BASE_DIR / "backups"))

# --------------------------------------------------------------------------- email
EMAIL_HOST = env("EMAIL_HOST", default="")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=True)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="no-reply@example.com")

# --------------------------------------------------------------------------- celery
REDIS_URL = env("REDIS_URL")
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = env("REDIS_URL")
CELERY_TASK_ALWAYS_EAGER = env("CELERY_TASK_ALWAYS_EAGER")
CELERY_TASK_TIME_LIMIT = 10 * 60
CELERY_TIMEZONE = TIME_ZONE
#: The same jobs can be run from cron with `manage.py`; see the README. Not both.
CELERY_BEAT_SCHEDULE = {
    "messages": {"task": "apps.notifications.tasks.send_messages", "schedule": 60.0},
    "daily-messages": {
        "task": "apps.notifications.tasks.send_daily_messages",
        "schedule": crontab(hour=9, minute=0),
    },
    "reports": {"task": "apps.reports.tasks.send_reports", "schedule": crontab(hour="6-9", minute=15)},
    "online-payments": {"task": "apps.portal.tasks.check_online_payments", "schedule": 600.0},
    "webhooks": {"task": "apps.api.tasks.send_webhooks", "schedule": 60.0},
    # Just after midnight: last night's ward charges, then the sign-ins of people who have left.
    "ipd-charges": {"task": "apps.ipd.tasks.post_ipd_charges", "schedule": crontab(hour=0, minute=15)},
    "close-staff-accounts": {
        "task": "apps.hrm.tasks.close_staff_accounts",
        "schedule": crontab(hour=0, minute=20),
    },
    "tidy-blood-bank": {
        "task": "apps.bloodbank.tasks.tidy_blood_bank",
        "schedule": crontab(hour="*/3", minute=30),
    },
}

#: Let a listener's mistake through instead of only logging it. The tests do, so that one which
#: never worked is found there and not by a hospital wondering why nobody was told.
EVENTS_RAISE = False

#: How many proxies of ours stand in front of the application. The address somebody comes from
#: is read that many places from the end of X-Forwarded-For; with nought it is not read at all.
TRUSTED_PROXIES = env.int("TRUSTED_PROXIES", default=0)

# --------------------------------------------------------------------------- REST API
#: An access token cannot outlive this. A refresh token runs out after this long unused.
API_ACCESS_LIFETIME = timedelta(minutes=15)
API_REFRESH_LIFETIME = timedelta(days=30)
#: For one key or person, and for everybody at one hospital together.
API_CALLS_PER_MINUTE = env.int("API_CALLS_PER_MINUTE", default=120)
API_HOSPITAL_CALLS_PER_MINUTE = env.int("API_HOSPITAL_CALLS_PER_MINUTE", default=600)

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["apps.api.base.HospitalAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["apps.api.base.HospitalOpen", "apps.api.base.MayDo"],
    "DEFAULT_THROTTLE_CLASSES": ["apps.api.base.HospitalThrottle"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_PAGINATION_CLASS": "apps.api.base.Pages",
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
        "apps.api.base.SteadyOrdering",
    ],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "apps.api.base.say_what_went_wrong",
    "UNAUTHENTICATED_USER": None,
    "TEST_REQUEST_DEFAULT_FORMAT": "json",
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Hospital Management System API",
    "VERSION": "1.0",
    "DESCRIPTION": (
        "Read and change one hospital's records. Which hospital is decided by the key or token you "
        "send, so no call names it.\n\nSend `Authorization: Bearer <key>`. A key is made under "
        "**API keys** in the hospital's own settings. An app that staff sign in to gets a token from "
        "`/api/v1/auth/token/` instead, and may do what that person's role may."
    ),
    "SERVE_INCLUDE_SCHEMA": False,
    "SERVE_PERMISSIONS": ["rest_framework.permissions.AllowAny"],
    "SERVE_AUTHENTICATION": [],
    "COMPONENT_SPLIT_REQUEST": True,
    "SCHEMA_PATH_PREFIX": "/api/v1",
    "SWAGGER_UI_DIST": "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14",
    "SWAGGER_UI_FAVICON_HREF": "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14/favicon-32x32.png",
    "ENUM_NAME_OVERRIDES": {
        "AppointmentStatus": "apps.appointments.models.AppointmentStatus",
        "AdmissionStatus": "apps.ipd.models.AdmissionStatus",
        "BillStatus": "apps.billing.models.BillStatus",
        "BillKind": "apps.billing.models.BillKind",
        "ConsultationStatus": "apps.emr.models.ConsultationStatus",
        "LabOrderStatus": "apps.lab.models.OrderStatus",
        "ReceiptKind": "apps.billing.models.ReceiptKind",
    },
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.hooks.postprocess_schema_enums",
        "apps.api.schema.add_refusals",
    ],
}

# --------------------------------------------------------------------------- misc
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "hms-default",
    }
}

CRISPY_ALLOWED_TEMPLATE_PACKS = "bootstrap5"
CRISPY_TEMPLATE_PACK = "bootstrap5"
MESSAGE_STORAGE = "django.contrib.messages.storage.session.SessionStorage"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{asctime} [{levelname}] {name}: {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "verbose"},
        "file": {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": BASE_DIR / "logs" / "hms.log",
            "maxBytes": 5 * 1024 * 1024,
            "backupCount": 5,
            "formatter": "verbose",
        },
    },
    "root": {"handlers": ["console", "file"], "level": "INFO"},
    "loggers": {
        "django.db.backends": {"level": "WARNING", "handlers": ["console"], "propagate": False},
        "apps": {"level": "DEBUG", "handlers": ["console", "file"], "propagate": False},
    },
}
(BASE_DIR / "logs").mkdir(exist_ok=True)
