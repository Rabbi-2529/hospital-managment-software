from django.urls import path

from . import views

app_name = "subscription"

urlpatterns = [
    path("", views.BillingOverview.as_view(), name="overview"),
    path("locked/", views.LockedView.as_view(), name="locked"),
    path("invoices/data/", views.InvoiceTable.as_view(), name="invoice_data"),
    path("invoices/<int:pk>/", views.InvoiceDetail.as_view(), name="invoice_detail"),
]
