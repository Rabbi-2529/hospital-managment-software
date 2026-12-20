from django.urls import path

from . import views

app_name = "platform"

urlpatterns = [
    path("", views.ConsoleHome.as_view(), name="home"),
    path("system/", views.PlatformIdentityView.as_view(), name="identity"),
    path("apps/", views.AppDownloadsView.as_view(), name="apps"),
    path("apps/<slug:kind>/", views.AppDownloadEditView.as_view(), name="app_edit"),
    path("licence/", views.LicenceView.as_view(), name="licence"),
    path("charts/", views.chart_data, name="chart_data"),
    # hospitals
    path("hospitals/", views.TenantListView.as_view(), name="tenant_list"),
    path("hospitals/data/", views.TenantTable.as_view(), name="tenant_data"),
    path("hospitals/new/", views.TenantCreateView.as_view(), name="tenant_create"),
    path("hospitals/<int:pk>/", views.TenantDetailView.as_view(), name="tenant_detail"),
    path("hospitals/<int:pk>/edit/", views.TenantUpdateView.as_view(), name="tenant_edit"),
    path("hospitals/<int:pk>/suspend/", views.TenantSuspendView.as_view(), name="tenant_suspend"),
    path("hospitals/<int:pk>/reactivate/", views.TenantReactivateView.as_view(), name="tenant_reactivate"),
    path("hospitals/<int:pk>/plan/", views.TenantPlanView.as_view(), name="tenant_plan"),
    path("hospitals/<int:pk>/extend/", views.TenantExtendView.as_view(), name="tenant_extend"),
    path("hospitals/<int:pk>/password/", views.TenantPasswordView.as_view(), name="tenant_password"),
    path("hospitals/<int:pk>/modules/", views.TenantFeaturesView.as_view(), name="tenant_features"),
    path("hospitals/<int:pk>/cancel/", views.tenant_cancel, name="tenant_cancel"),
    path("hospitals/<int:pk>/domains/", views.tenant_add_domain, name="tenant_add_domain"),
    path("hospitals/<int:pk>/invoice/", views.TenantInvoiceCreateView.as_view(), name="tenant_invoice"),
    path("hospitals/<int:pk>/view-as/", views.ImpersonateStartView.as_view(), name="impersonate_start"),
    # billing
    path("invoices/", views.InvoiceListView.as_view(), name="invoice_list"),
    path("invoices/data/", views.InvoiceTable.as_view(), name="invoice_data"),
    path("invoices/<int:pk>/", views.InvoiceDetailView.as_view(), name="invoice_detail"),
    path("invoices/<int:pk>/pay/", views.InvoicePaymentView.as_view(), name="invoice_pay"),
    path("invoices/<int:pk>/void/", views.invoice_void, name="invoice_void"),
    # plans
    path("plans/", views.PlanListView.as_view(), name="plan_list"),
    path("plans/new/", views.PlanCreateView.as_view(), name="plan_create"),
    path("plans/<int:pk>/", views.PlanUpdateView.as_view(), name="plan_edit"),
    # announcements
    path("announcements/", views.AnnouncementListView.as_view(), name="announcement_list"),
    path("announcements/new/", views.AnnouncementCreateView.as_view(), name="announcement_create"),
    path("announcements/<int:pk>/", views.AnnouncementUpdateView.as_view(), name="announcement_edit"),
    path(
        "announcements/<int:pk>/delete/",
        views.AnnouncementDeleteView.as_view(),
        name="announcement_delete",
    ),
    # support
    path("support/", views.TicketListView.as_view(), name="ticket_list"),
    path("support/data/", views.TicketTable.as_view(), name="ticket_data"),
    path("support/<int:pk>/", views.TicketDetailView.as_view(), name="ticket_detail"),
    path("support/<int:pk>/reply/", views.ticket_reply, name="ticket_reply"),
    path("support/<int:pk>/assign/", views.ticket_assign, name="ticket_assign"),
    # audit, usage, signups
    path("view-as/stop/", views.impersonate_stop, name="impersonate_stop"),
    path("view-as/log/", views.ImpersonationLogView.as_view(), name="impersonation_log"),
    path("usage/", views.UsageView.as_view(), name="usage"),
    path("signups/", views.SignupListView.as_view(), name="signup_list"),
    path("signups/demo/<int:pk>/handled/", views.demo_mark_handled, name="demo_handled"),
]
