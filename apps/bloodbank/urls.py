from django.urls import path

from . import views

app_name = "bloodbank"

urlpatterns = [
    path("", views.HomeView.as_view(), name="home"),
    path("minimums/", views.MinimumsView.as_view(), name="minimums"),
    path("donors/", views.DonorListView.as_view(), name="donors"),
    path("donors/data/", views.DonorTable.as_view(), name="donors_data"),
    path("donors/new/", views.DonorAddView.as_view(), name="donor_add"),
    path("donors/<int:pk>/", views.DonorView.as_view(), name="donor"),
    path("donors/<int:pk>/edit/", views.DonorEditView.as_view(), name="donor_edit"),
    path("camps/", views.CampListView.as_view(), name="camps"),
    path("camps/data/", views.CampTable.as_view(), name="camps_data"),
    path("camps/new/", views.CampAddView.as_view(), name="camp_add"),
    path("camps/<int:pk>/", views.CampView.as_view(), name="camp"),
    path("camps/<int:pk>/edit/", views.CampEditView.as_view(), name="camp_edit"),
    path("donations/", views.DonationListView.as_view(), name="donations"),
    path("donations/data/", views.DonationTable.as_view(), name="donations_data"),
    path("donations/<int:pk>/", views.DonationView.as_view(), name="donation"),
    path("donations/<int:pk>/labels/", views.LabelsView.as_view(), name="labels"),
    path("stock/", views.UnitListView.as_view(), name="units"),
    path("stock/data/", views.UnitTable.as_view(), name="units_data"),
    path("stock/receive/", views.ReceiveView.as_view(), name="receive"),
    path("stock/<int:pk>/", views.UnitView.as_view(), name="unit"),
    path("requests/", views.RequestListView.as_view(), name="requests"),
    path("requests/data/", views.RequestTable.as_view(), name="requests_data"),
    path("requests/new/", views.AskView.as_view(), name="request_add"),
    path("requests/<int:pk>/", views.RequestView.as_view(), name="request"),
    path("issues/", views.IssueListView.as_view(), name="issues"),
    path("issues/data/", views.IssueTable.as_view(), name="issues_data"),
    path("issues/<int:pk>/", views.IssueView.as_view(), name="issue"),
    path("issues/<int:pk>/print/", views.IssuePrintView.as_view(), name="issue_print"),
]
