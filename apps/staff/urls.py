from django.urls import path

from . import views

app_name = "staff"

urlpatterns = [
    path("doctors/", views.DoctorListView.as_view(), name="doctor_list"),
    path("doctors/data/", views.DoctorTable.as_view(), name="doctor_data"),
    path("doctors/new/", views.DoctorFormView.as_view(), name="doctor_add"),
    path("doctors/directory/", views.DoctorDirectoryView.as_view(), name="directory"),
    path("doctors/<int:pk>/", views.DoctorDetailView.as_view(), name="doctor_detail"),
    path("doctors/<int:pk>/edit/", views.DoctorFormView.as_view(), name="doctor_edit"),
    path("doctors/<int:pk>/remove/", views.DoctorDeleteView.as_view(), name="doctor_delete"),
    path("doctors/<int:pk>/add/<str:kind>/", views.DoctorSubFormView.as_view(), name="doctor_sub_add"),
    path(
        "doctors/<int:pk>/remove/<str:kind>/<int:row_pk>/",
        views.DoctorSubDeleteView.as_view(),
        name="doctor_sub_delete",
    ),
    path("roster/", views.RosterView.as_view(), name="roster"),
    path("roster/feed/", views.RosterFeedView.as_view(), name="roster_feed"),
    path("roster/add/", views.RosterAddView.as_view(), name="roster_add"),
    path("roster/add-many/", views.RosterBulkAddView.as_view(), name="roster_bulk_add"),
    path("roster/<int:pk>/remove/", views.RosterDeleteView.as_view(), name="roster_delete"),
]
