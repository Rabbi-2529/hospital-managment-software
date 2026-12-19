from django.urls import path

from . import views

app_name = "appointments"

urlpatterns = [
    path("", views.AppointmentListView.as_view(), name="list"),
    path("data/", views.AppointmentTable.as_view(), name="data"),
    path("book/", views.BookView.as_view(), name="book"),
    path("slots/", views.SlotsView.as_view(), name="slots"),
    path("next-free/", views.NextFreeView.as_view(), name="next_free"),
    path("calendar/", views.CalendarView.as_view(), name="calendar"),
    path("calendar/feed/", views.CalendarFeedView.as_view(), name="calendar_feed"),
    path("calendar/doctors/", views.CalendarResourcesView.as_view(), name="calendar_resources"),
    path("queue/", views.QueueView.as_view(), name="queue"),
    path("queue/call-next/", views.CallNextView.as_view(), name="call_next"),
    path("board/", views.BoardView.as_view(), name="board"),
    path("board/feed/", views.BoardFeedView.as_view(), name="board_feed"),
    path("waiting-list/", views.WaitingListView.as_view(), name="waiting_list"),
    path("waiting-list/add/", views.WaitingListAddView.as_view(), name="waiting_list_add"),
    path("waiting-list/<int:pk>/book/", views.WaitingListBookView.as_view(), name="waiting_list_book"),
    path("waiting-list/<int:pk>/close/", views.WaitingListCloseView.as_view(), name="waiting_list_close"),
    path("doctor/<int:pk>/day/", views.DoctorDayView.as_view(), name="doctor_day"),
    path("patient/<int:patient_pk>/book/", views.PatientAppointmentsView.as_view(), name="book_for_patient"),
    path("<int:pk>/", views.AppointmentDetailView.as_view(), name="detail"),
    path("<int:pk>/reschedule/", views.RescheduleView.as_view(), name="reschedule"),
    path("<int:pk>/cancel/", views.CancelView.as_view(), name="cancel"),
    path("<int:pk>/<slug:action>/", views.QueueActionView.as_view(), name="queue_action"),
]
