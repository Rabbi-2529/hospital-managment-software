from django.urls import path

from . import views

app_name = "radiology"

urlpatterns = [
    path("", views.WorklistView.as_view(), name="worklist"),
    path("diary/", views.DiaryView.as_view(), name="diary"),
    path("studies/", views.StudyListView.as_view(), name="list"),
    path("studies/data/", views.StudyTable.as_view(), name="data"),
    path("studies/new/", views.StudyRequestView.as_view(), name="add"),
    path("studies/<int:pk>/", views.StudyDetailView.as_view(), name="detail"),
    path("studies/<int:pk>/book/", views.ScheduleView.as_view(), name="schedule"),
    path("studies/<int:pk>/start/", views.StartView.as_view(), name="start"),
    path("studies/<int:pk>/finish/", views.CompleteView.as_view(), name="complete"),
    path("studies/<int:pk>/cancel/", views.CancelView.as_view(), name="cancel"),
    path("studies/<int:pk>/files/", views.AttachView.as_view(), name="attach"),
    path("studies/<int:pk>/files/<int:file_pk>/", views.FileView.as_view(), name="file"),
    path("studies/<int:pk>/write/", views.ReportEditView.as_view(), name="report_edit"),
    path("studies/<int:pk>/told/", views.CriticalCallView.as_view(), name="critical_call"),
    path("studies/<int:pk>/addendum/", views.AddendumView.as_view(), name="addendum"),
    path("studies/<int:pk>/report/", views.ReportPrintView.as_view(), name="report"),
    path("studies/<int:pk>/qr.svg", views.StudyQrView.as_view(), name="qr"),
    path("verify/<slug:slug>/<str:token>/", views.PublicVerifyView.as_view(), name="verify"),
]
