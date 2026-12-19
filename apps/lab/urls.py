from django.urls import path

from . import views

app_name = "lab"

urlpatterns = [
    path("", views.WorklistView.as_view(), name="worklist"),
    path("turnaround/", views.TurnaroundView.as_view(), name="turnaround"),
    path("catalogue/", views.CatalogueView.as_view(), name="catalogue"),
    path("catalogue/data/", views.LabTestTable.as_view(), name="test_data"),
    path("catalogue/new/", views.TestFormView.as_view(), name="test_add"),
    path("catalogue/<int:pk>/", views.TestDetailView.as_view(), name="test_detail"),
    path("catalogue/<int:pk>/edit/", views.TestFormView.as_view(), name="test_edit"),
    path("catalogue/<int:pk>/parameter/", views.ParameterAddView.as_view(), name="parameter_add"),
    path(
        "catalogue/<int:pk>/parameter/<int:parameter_pk>/delete/",
        views.ParameterDeleteView.as_view(),
        name="parameter_delete",
    ),
    path(
        "catalogue/<int:pk>/parameter/<int:parameter_pk>/range/",
        views.RangeAddView.as_view(),
        name="range_add",
    ),
    path(
        "catalogue/<int:pk>/range/<int:range_pk>/delete/",
        views.RangeDeleteView.as_view(),
        name="range_delete",
    ),
    path("orders/", views.OrderListView.as_view(), name="order_list"),
    path("orders/data/", views.LabOrderTable.as_view(), name="order_data"),
    path("orders/new/", views.OrderCreateView.as_view(), name="order_add"),
    path("orders/<int:pk>/", views.OrderDetailView.as_view(), name="order_detail"),
    path("orders/<int:pk>/collect/", views.CollectView.as_view(), name="collect"),
    path("orders/<int:pk>/sample/<int:sample_pk>/receive/", views.ReceiveView.as_view(), name="receive"),
    path("orders/<int:pk>/sample/<int:sample_pk>/reject/", views.RejectSampleView.as_view(), name="reject"),
    path("orders/<int:pk>/results/", views.EnterResultsView.as_view(), name="enter_results"),
    path("orders/<int:pk>/verify/", views.VerifyView.as_view(), name="verify_order"),
    path("orders/<int:pk>/release/", views.ReleaseView.as_view(), name="release"),
    path("orders/<int:pk>/cancel/", views.CancelOrderView.as_view(), name="cancel"),
    path("orders/<int:pk>/report/", views.ReportView.as_view(), name="report"),
    path(
        "orders/<int:pk>/result/<int:result_pk>/amend/", views.AmendResultView.as_view(), name="amend_result"
    ),
    path(
        "orders/<int:pk>/result/<int:result_pk>/told/", views.CriticalCallView.as_view(), name="critical_call"
    ),
    path("orders/<int:pk>/qr.svg", views.OrderQrView.as_view(), name="order_qr"),
    path("sample/<int:pk>/label/", views.SampleLabelView.as_view(), name="sample_label"),
    path("patient/<int:patient_pk>/", views.PatientLabView.as_view(), name="patient"),
    path("patient/<int:patient_pk>/trend/<int:parameter_pk>/", views.TrendView.as_view(), name="trend"),
    path("verify/<slug:slug>/<str:token>/", views.PublicVerifyView.as_view(), name="verify"),
]
