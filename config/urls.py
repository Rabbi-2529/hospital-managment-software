from django.conf import settings
from django.contrib import admin
from django.urls import include, path

from apps.core import media as core_media
from apps.core import views as core_views
from apps.core import webapp
from apps.pharmacy import views_shop as pharmacy_shop
from apps.tenants import hosts as tenant_hosts

urlpatterns = [
    path("admin/", admin.site.urls),
    path("healthz", core_views.healthz, name="healthz"),
    # Installing the site as an app, on a phone or a computer, and our own apps finding it.
    path("manifest.webmanifest", webapp.staff_manifest, name="webapp_manifest"),
    path("portal/manifest.webmanifest", webapp.patient_manifest, name="webapp_portal_manifest"),
    path("sw.js", webapp.service_worker, name="webapp_sw"),
    path("offline/", webapp.offline, name="webapp_offline"),
    path("app/change-server/", webapp.change_server, name="webapp_change_server"),
    path(".well-known/hms-app.json", webapp.hello, name="webapp_hello"),
    path("accounts/", include("apps.accounts.urls")),
    path("settings/", include("apps.branding.urls")),
    path("subscription/", include("apps.subscriptions.urls")),
    path("platform/", include("apps.platform.urls")),
    path("masters/", include("apps.masters.urls")),
    path("patients/", include("apps.patients.urls")),
    path("staff/", include("apps.staff.urls")),
    path("appointments/", include("apps.appointments.urls")),
    path("emr/", include("apps.emr.urls")),
    path("lab/", include("apps.lab.urls")),
    path("imaging/", include("apps.radiology.urls")),
    path("ipd/", include("apps.ipd.urls")),
    path("pharmacy/", include("apps.pharmacy.urls")),
    path("theatre/", include("apps.theatre.urls")),
    path("emergency/", include("apps.emergency.urls")),
    path("inventory/", include("apps.inventory.urls")),
    path("billing/", include("apps.billing.urls")),
    path("blood-bank/", include("apps.bloodbank.urls")),
    path("ambulance/", include("apps.ambulance.urls")),
    path("hr/", include("apps.hrm.urls")),
    path("books/", include("apps.accounting.urls")),
    path("audit/", include("apps.audit.urls")),
    path("reports/", include("apps.reports.urls")),
    path("notifications/", include("apps.notifications.urls")),
    path("portal/", include("apps.portal.urls")),
    path("online/", include("apps.portal.desk_urls")),
    path("api/", include("apps.api.urls")),
    path("integrations/", include("apps.api.desk_urls")),
    # A pharmacy bill texted to the customer: the signed link is the key, nobody signs in.
    path("r/<str:token>/", pharmacy_shop.public_receipt, name="pharmacy_receipt"),
    path("", include("apps.core.urls")),
    # The public site owns "/". `core:home` at /home/ is the router that sends a
    # signed-in visitor to their dashboard or to the console.
    path("", include("apps.public.urls")),
]

# Uploads go through a view that checks whose they are, in development and in production.
urlpatterns.insert(0, path(f"{settings.MEDIA_URL.strip('/')}/<path:path>", core_media.serve, name="media"))
# Asked by Caddy before it fetches a certificate for a hostname it has not seen.
urlpatterns.insert(0, path(".well-known/hms-domain-check/", tenant_hosts.domain_check, name="domain_check"))

handler400 = "apps.core.views.bad_request"
handler403 = "apps.core.views.permission_denied"
handler404 = "apps.core.views.page_not_found"
handler500 = "apps.core.views.server_error"
