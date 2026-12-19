from django.urls import path

from . import views

app_name = "patients"

urlpatterns = [
    path("", views.PatientListView.as_view(), name="list"),
    path("data/", views.PatientTable.as_view(), name="data"),
    path("new/", views.PatientCreateView.as_view(), name="add"),
    path("duplicate-check/", views.DuplicateCheckView.as_view(), name="duplicate_check"),
    path("duplicates/", views.PossibleDuplicatesView.as_view(), name="duplicates"),
    path("lookup/", views.PatientLookupView.as_view(), name="lookup"),
    path("<int:pk>/", views.PatientDetailView.as_view(), name="detail"),
    path("<int:pk>/edit/", views.PatientUpdateView.as_view(), name="edit"),
    path("<int:pk>/card/", views.PatientCardView.as_view(), name="card"),
    path("<int:pk>/qr.svg", views.PatientQRView.as_view(), name="qr"),
    path("<int:pk>/add/<str:kind>/", views.PatientSubFormView.as_view(), name="sub_add"),
    path("<int:pk>/remove/<str:kind>/<int:row_pk>/", views.PatientSubDeleteView.as_view(), name="sub_delete"),
    path("<int:pk>/merge/<int:other_pk>/", views.MergeView.as_view(), name="merge"),
]
