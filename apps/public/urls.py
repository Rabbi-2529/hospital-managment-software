from django.urls import path

from . import views

app_name = "public"

urlpatterns = [
    path("", views.HomeView.as_view(), name="home"),
    path("features/", views.FeaturesView.as_view(), name="features"),
    path("pricing/", views.PricingView.as_view(), name="pricing"),
    path("contact/", views.ContactView.as_view(), name="contact"),
    path("contact/thanks/", views.ContactThanksView.as_view(), name="contact_thanks"),
    path("terms/", views.terms, name="terms"),
    path("privacy/", views.privacy, name="privacy"),
    path("signup/", views.SignupView.as_view(), name="signup"),
    path("signup/check-email/", views.SignupCheckEmailView.as_view(), name="signup_check_email"),
    path("signup/available/", views.slug_available, name="slug_available"),
    path("signup/verify/<str:token>/", views.signup_verify, name="signup_verify"),
    path("signup/setup/<str:token>/", views.SignupSetupView.as_view(), name="signup_setup"),
]
