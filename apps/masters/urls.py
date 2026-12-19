"""Master-data URLs.

The generic list routes carry a `slug` that names the master, so one set of patterns
covers every list in `registry.py`. Specific screens -- service pricing, numbering,
the ward board, the branch switcher -- sit above them with their own paths.
"""

from django.urls import path

from . import views
from .branch import switch_branch

app_name = "masters"

urlpatterns = [
    path("", views.MasterIndexView.as_view(), name="index"),
    # Specific screens first: a bare slug pattern would otherwise swallow them.
    path("branch/<int:pk>/switch/", switch_branch, name="switch_branch"),
    path("numbering/", views.SeriesListView.as_view(), name="series"),
    path("numbering/new/", views.SeriesFormView.as_view(), name="series_add"),
    path("numbering/<int:pk>/", views.SeriesFormView.as_view(), name="series_edit"),
    path("ward-board/", views.WardBoardView.as_view(), name="ward_board"),
    path("services/<int:pk>/detail/", views.ServiceDetailView.as_view(), name="service_detail"),
    path("services/<int:pk>/prices/", views.ServicePriceCreateView.as_view(), name="service_price_add"),
    path(
        "services/<int:pk>/prices/<int:price_pk>/delete/",
        views.ServicePriceDeleteView.as_view(),
        name="service_price_delete",
    ),
    # Generic, registry-driven.
    path("<slug:slug>/", views.MasterListView.as_view(), name="list"),
    path("<slug:slug>/data/", views.MasterTableView.as_view(), name="data"),
    path("<slug:slug>/new/", views.MasterFormView.as_view(), name="add"),
    path("<slug:slug>/import/", views.MasterImportView.as_view(), name="import"),
    path("<slug:slug>/template/", views.MasterTemplateView.as_view(), name="template"),
    path("<slug:slug>/export/", views.MasterExportView.as_view(), name="export"),
    path("<slug:slug>/<int:pk>/", views.MasterFormView.as_view(), name="edit"),
    path("<slug:slug>/<int:pk>/delete/", views.MasterDeleteView.as_view(), name="delete"),
]
