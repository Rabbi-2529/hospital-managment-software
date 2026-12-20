from django.urls import path

from . import views
from .search import omnisearch_view
from .select2 import select2_view

app_name = "core"

urlpatterns = [
    path("home/", views.home, name="home"),
    path("dashboard/", views.DashboardView.as_view(), name="dashboard"),
    path("guide/", views.GuideView.as_view(), name="guide"),
    path("get-the-app/", views.GetAppView.as_view(), name="get_app"),
    path("select2/<str:key>/", select2_view, name="select2"),
    path("search/", omnisearch_view, name="omnisearch"),
]
