from django.urls import path

from . import views

app_name = "reports"

urlpatterns = [
    path("", views.HomeView.as_view(), name="home"),
    path("scheduled/new/", views.ScheduleAddView.as_view(), name="schedule_add"),
    path("scheduled/<int:pk>/", views.ScheduleView.as_view(), name="schedule"),
    path("<slug:key>/", views.ReportView.as_view(), name="report"),
]
