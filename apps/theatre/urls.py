from django.urls import path

from . import views

app_name = "theatre"

urlpatterns = [
    path("", views.DiaryView.as_view(), name="diary"),
    path("list/", views.SurgeryListView.as_view(), name="list"),
    path("data/", views.SurgeryTable.as_view(), name="data"),
    path("new/", views.RequestView.as_view(), name="add"),
    path("<int:pk>/", views.SurgeryView.as_view(), name="detail"),
    path("<int:pk>/book/", views.BookView.as_view(), name="book"),
    path("<int:pk>/put-off/", views.PutOffView.as_view(), name="put_off"),
    path("<int:pk>/consent/", views.ConsentView.as_view(), name="consent"),
    path("<int:pk>/check/", views.CheckView.as_view(), name="check"),
    path("<int:pk>/move/", views.MoveView.as_view(), name="move"),
    path("<int:pk>/items/", views.ItemView.as_view(), name="item_add"),
    path("<int:pk>/items/<int:item_pk>/back/", views.ItemBackView.as_view(), name="item_back"),
    path("<int:pk>/note/", views.NoteView.as_view(), name="note"),
    path("<int:pk>/note/print/", views.NotePrintView.as_view(), name="note_print"),
]
