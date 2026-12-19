from django.urls import path

from . import views

app_name = "accounting"

urlpatterns = [
    path("", views.HomeView.as_view(), name="home"),
    path("rebuild/", views.RebuildView.as_view(), name="rebuild"),
    path("chart/", views.ChartView.as_view(), name="chart"),
    path("chart/new/", views.HeadingAddView.as_view(), name="heading_add"),
    path("chart/<int:pk>/edit/", views.HeadingEditView.as_view(), name="heading_edit"),
    path("chart/<int:pk>/", views.AccountView.as_view(), name="account"),
    path("journal/", views.JournalView.as_view(), name="journal"),
    path("journal/new/", views.JournalAddView.as_view(), name="journal_add"),
    path("journal/<int:pk>/", views.EntryView.as_view(), name="entry"),
    path("money/", views.MoneyEntriesView.as_view(), name="money"),
    path("money/new/", views.MoneyEntryAddView.as_view(), name="money_add"),
    path("moves/", views.FundMovesView.as_view(), name="moves"),
    path("moves/new/", views.FundMoveAddView.as_view(), name="move_add"),
]
