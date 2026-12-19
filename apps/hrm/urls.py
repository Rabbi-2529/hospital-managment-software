from django.urls import path

from . import views, views_pay

app_name = "hrm"

urlpatterns = [
    path("", views.HomeView.as_view(), name="home"),
    path("me/", views.MeView.as_view(), name="me"),
    path("me/check/", views.CheckView.as_view(), name="check"),
    path("staff/", views.EmployeeListView.as_view(), name="employees"),
    path("staff/data/", views.EmployeeTable.as_view(), name="employees_data"),
    path("staff/new/", views.EmployeeAddView.as_view(), name="employee_add"),
    path("staff/<int:pk>/", views.EmployeeView.as_view(), name="employee"),
    path("staff/<int:pk>/edit/", views.EmployeeEditView.as_view(), name="employee_edit"),
    path("contracts/<int:pk>/file/", views.ContractFileView.as_view(), name="contract_file"),
    path("documents/<int:pk>/file/", views.DocumentFileView.as_view(), name="document_file"),
    path("attendance/", views.DayView.as_view(), name="attendance"),
    path("attendance/month/", views.RegisterView.as_view(), name="register"),
    path("attendance/import/", views.ImportView.as_view(), name="import"),
    path("attendance/overtime/", views.OvertimeView.as_view(), name="overtime"),
    path("leave/", views.LeaveListView.as_view(), name="leaves"),
    path("leave/data/", views.LeaveTable.as_view(), name="leaves_data"),
    path("leave/new/", views.LeaveAddView.as_view(), name="leave_add"),
    path("leave/balances/", views.BalancesView.as_view(), name="balances"),
    path("leave/<int:pk>/", views.LeaveView.as_view(), name="leave"),
    path("reports/", views.ReportsView.as_view(), name="reports"),
    path("pay/structures/", views_pay.StructureListView.as_view(), name="structures"),
    path("pay/structures/new/", views_pay.StructureEditView.as_view(), name="structure_add"),
    path("pay/structures/<int:pk>/", views_pay.StructureEditView.as_view(), name="structure"),
    path("pay/loans/", views_pay.LoanListView.as_view(), name="loans"),
    path("pay/loans/data/", views_pay.LoanTable.as_view(), name="loans_data"),
    path("pay/loans/new/", views_pay.LoanAddView.as_view(), name="loan_add"),
    path("pay/loans/<int:pk>/", views_pay.LoanView.as_view(), name="loan"),
    path("pay/runs/", views_pay.RunListView.as_view(), name="runs"),
    path("pay/runs/<int:pk>/", views_pay.RunView.as_view(), name="run"),
    path("pay/runs/<int:pk>/bank.xlsx", views_pay.BankFileView.as_view(), name="bank_file"),
    path("pay/runs/<int:pk>/print/", views_pay.RunPrintView.as_view(), name="run_print"),
    path("pay/slips/<int:pk>/", views_pay.SlipView.as_view(), name="slip"),
    path("pay/slips/<int:pk>/print/", views_pay.SlipPrintView.as_view(), name="slip_print"),
]
