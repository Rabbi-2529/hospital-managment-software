from django.urls import path

from . import views

app_name = "notifications"

urlpatterns = [
    path("", views.NoticesView.as_view(), name="notices"),
    path("<int:pk>/", views.NoticeOpenView.as_view(), name="notice"),
    path("messages/", views.MessageListView.as_view(), name="messages"),
    path("messages/data/", views.MessageTable.as_view(), name="messages_data"),
    path("messages/<int:pk>/", views.MessageView.as_view(), name="message"),
    path("wording/", views.WordingListView.as_view(), name="wording"),
    path("wording/<slug:event>/<slug:channel>/", views.WordingView.as_view(), name="wording_edit"),
    path("gateways/", views.GatewayListView.as_view(), name="gateways"),
    path("gateways/<slug:channel>/", views.GatewayView.as_view(), name="gateway"),
    path("patients/<int:pk>/", views.PatientView.as_view(), name="patient"),
]
