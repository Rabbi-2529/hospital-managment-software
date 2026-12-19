from django.urls import path

from . import desk

app_name = "integrations"

urlpatterns = [
    path("keys/", desk.KeyListView.as_view(), name="keys"),
    path("keys/data/", desk.KeyTable.as_view(), name="keys_data"),
    path("keys/new/", desk.KeyAddView.as_view(), name="key_add"),
    path("keys/<int:pk>/", desk.KeyView.as_view(), name="key"),
    path("apps/", desk.SessionListView.as_view(), name="sessions"),
    path("apps/data/", desk.SessionTable.as_view(), name="sessions_data"),
    path("apps/<int:pk>/", desk.SessionView.as_view(), name="session"),
    path("webhooks/", desk.WebhookListView.as_view(), name="webhooks"),
    path("webhooks/data/", desk.WebhookTable.as_view(), name="webhooks_data"),
    path("webhooks/new/", desk.WebhookAddView.as_view(), name="webhook_add"),
    path("webhooks/<int:pk>/", desk.WebhookView.as_view(), name="webhook"),
    path("webhooks/<int:pk>/edit/", desk.WebhookEditView.as_view(), name="webhook_edit"),
]
