from django.urls import path

from . import views

app_name = "emergency"

urlpatterns = [
    path("", views.BoardView.as_view(), name="board"),
    path("now/", views.BoardNowView.as_view(), name="board_now"),
    path("new/", views.ArriveView.as_view(), name="add"),
    path("register/", views.RegisterView.as_view(), name="register"),
    path("register/data/", views.RegisterTable.as_view(), name="register_data"),
    path("cases/", views.CaseListView.as_view(), name="cases"),
    path("cases/data/", views.CaseTable.as_view(), name="cases_data"),
    path("<int:pk>/", views.VisitView.as_view(), name="detail"),
    path("<int:pk>/triage/", views.TriageView.as_view(), name="triage"),
    path("<int:pk>/place/", views.PlaceView.as_view(), name="place"),
    path("<int:pk>/see/", views.SeeView.as_view(), name="see"),
    path("<int:pk>/vitals/", views.VitalsView.as_view(), name="vitals"),
    path("<int:pk>/note/", views.NoteView.as_view(), name="note"),
    path("<int:pk>/legal/", views.LegalFlagView.as_view(), name="legal"),
    path("<int:pk>/leave/", views.LeaveView.as_view(), name="leave"),
    path("<int:pk>/death/", views.DeathView.as_view(), name="death"),
    path("<int:pk>/case/", views.CaseView.as_view(), name="case"),
    path("<int:pk>/case/print/", views.CasePrintView.as_view(), name="case_print"),
]
