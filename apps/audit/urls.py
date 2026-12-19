from django.urls import path

from . import views

app_name = "audit"

urlpatterns = [
    path("", views.AuditListView.as_view(), name="list"),
    path("data/", views.AuditTable.as_view(), name="table"),
    path("<int:pk>/", views.AuditEntryView.as_view(), name="entry"),
]
