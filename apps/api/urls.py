from django.urls import include, path, re_path

from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework.routers import SimpleRouter

from . import views

app_name = "api"

router = SimpleRouter()
for route, viewset in {
    "branches": views.BranchViewSet,
    "departments": views.DepartmentViewSet,
    "services": views.ServiceViewSet,
    "doctors": views.DoctorViewSet,
    "patients": views.PatientViewSet,
    "appointments": views.AppointmentViewSet,
    "consultations": views.ConsultationViewSet,
    "prescriptions": views.PrescriptionViewSet,
    "vitals": views.VitalsViewSet,
    "admissions": views.AdmissionViewSet,
    "lab-tests": views.LabTestViewSet,
    "lab-orders": views.LabOrderViewSet,
    "bills": views.BillViewSet,
    "receipts": views.ReceiptViewSet,
    "items": views.ItemViewSet,
    "item-stock": views.ItemLevelViewSet,
    "medicines": views.MedicineViewSet,
    "medicine-stock": views.MedicineStockViewSet,
}.items():
    router.register(route, viewset, basename=route)

v1 = [
    path("auth/token/", views.SignInView.as_view(), name="sign_in"),
    path("auth/refresh/", views.RefreshView.as_view(), name="refresh"),
    path("auth/sign-out/", views.SignOutView.as_view(), name="sign_out"),
    path("me/", views.WhoView.as_view(), name="me"),
    *router.urls,
]

urlpatterns = [
    path("v1/", include(v1)),
    path("schema/", SpectacularAPIView.as_view(), name="schema"),
    path("docs/", SpectacularSwaggerView.as_view(url_name="api:schema"), name="docs"),
    # Anything else, so that a wrong address is answered in JSON too.
    re_path(r"^.*$", views.nothing_here, name="nothing"),
]
