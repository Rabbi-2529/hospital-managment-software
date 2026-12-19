from django.urls import path

from . import views

app_name = "ambulance"

urlpatterns = [
    path("", views.HomeView.as_view(), name="home"),
    path("calendar/", views.CalendarView.as_view(), name="calendar"),
    path("calendar/feed/", views.CalendarFeedView.as_view(), name="calendar_feed"),
    path("trips/", views.TripListView.as_view(), name="trips"),
    path("trips/data/", views.TripTable.as_view(), name="trips_data"),
    path("trips/new/", views.TripAddView.as_view(), name="trip_add"),
    path("trips/<int:pk>/", views.TripView.as_view(), name="trip"),
    path("trips/<int:pk>/edit/", views.TripEditView.as_view(), name="trip_edit"),
    path("trips/<int:pk>/print/", views.TripPrintView.as_view(), name="trip_print"),
    path("vehicles/", views.VehicleListView.as_view(), name="vehicles"),
    path("vehicles/<int:pk>/", views.VehicleView.as_view(), name="vehicle"),
    path("report/", views.ReportView.as_view(), name="report"),
]
