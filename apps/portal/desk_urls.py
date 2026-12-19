"""The staff's side of the portal."""

from django.urls import path

from . import desk

app_name = "online"

urlpatterns = [
    path("accounts/", desk.AccountListView.as_view(), name="accounts"),
    path("accounts/data/", desk.AccountTable.as_view(), name="accounts_data"),
    path("accounts/<int:pk>/", desk.AccountView.as_view(), name="account"),
    path("patients/<int:pk>/", desk.PatientAccessView.as_view(), name="patient"),
    path("payments/", desk.PaymentListView.as_view(), name="payments"),
    path("payments/data/", desk.PaymentTable.as_view(), name="payments_data"),
    path("payments/<int:pk>/", desk.PaymentView.as_view(), name="payment"),
    path("settings/", desk.SettingView.as_view(), name="settings"),
]
