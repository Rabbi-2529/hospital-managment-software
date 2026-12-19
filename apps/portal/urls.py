from django.urls import path

from . import views

app_name = "portal"

urlpatterns = [
    path("", views.RootView.as_view(), name="root"),
    path("<slug:slug>/", views.HomeView.as_view(), name="home"),
    path("<slug:slug>/sign-in/", views.SignInView.as_view(), name="sign_in"),
    path("<slug:slug>/sign-out/", views.SignOutView.as_view(), name="sign_out"),
    path("<slug:slug>/join/", views.JoinView.as_view(), name="join"),
    path("<slug:slug>/join/<uuid:token>/", views.JoinCodeView.as_view(), name="join_code"),
    path("<slug:slug>/forgot/", views.ForgotView.as_view(), name="forgot"),
    path("<slug:slug>/forgot/<uuid:token>/", views.ResetView.as_view(), name="reset"),
    path("<slug:slug>/people/", views.PeopleView.as_view(), name="people"),
    path("<slug:slug>/visits/", views.VisitsView.as_view(), name="visits"),
    path("<slug:slug>/book/", views.BookView.as_view(), name="book"),
    path("<slug:slug>/book/<int:pk>/", views.BookDoctorView.as_view(), name="book_doctor"),
    path("<slug:slug>/papers/", views.PapersView.as_view(), name="papers"),
    path("<slug:slug>/prescription/<int:pk>/", views.PrescriptionView.as_view(), name="prescription"),
    path("<slug:slug>/lab/<int:pk>/", views.LabView.as_view(), name="lab"),
    path("<slug:slug>/imaging/<int:pk>/", views.ImagingView.as_view(), name="imaging"),
    path("<slug:slug>/bills/", views.BillsView.as_view(), name="bills"),
    path("<slug:slug>/bills/<int:pk>/", views.BillView.as_view(), name="bill"),
    path("<slug:slug>/bills/<int:pk>/pay/", views.PayView.as_view(), name="pay"),
    path("<slug:slug>/receipts/<int:pk>/", views.ReceiptView.as_view(), name="receipt"),
    path("<slug:slug>/payment/<uuid:reference>/back/", views.BackView.as_view(), name="back"),
    path("<slug:slug>/payment/<uuid:reference>/", views.PaymentView.as_view(), name="payment"),
    path("<slug:slug>/me/", views.MeView.as_view(), name="me"),
]
