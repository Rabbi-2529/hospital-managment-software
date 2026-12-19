"""Forms a stranger fills in, before they have an account.

These get stricter validation than the internal ones: anything here is reachable by
anybody on the internet.
"""

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.translation import gettext_lazy as _

from apps.branding.presets import builtin_choices
from apps.subscriptions.models import Plan
from apps.tenants.services import SlugUnavailable, check_slug, normalise_slug

from .models import DemoRequest, SignupRequest

CONTROL = {"class": "form-control"}


class SignupForm(forms.ModelForm):
    """Step one: who are you, and what do you want to be called?

    Deliberately short. Everything else is asked after the email is verified, when the
    person has already shown they are real.
    """

    class Meta:
        model = SignupRequest
        fields = ["hospital_name", "slug", "admin_name", "admin_email", "phone", "country", "plan"]
        widgets = {
            "hospital_name": forms.TextInput(attrs={**CONTROL, "placeholder": _("City General Hospital")}),
            "slug": forms.TextInput(attrs={**CONTROL, "placeholder": _("city-general")}),
            "admin_name": forms.TextInput(attrs=CONTROL),
            "admin_email": forms.EmailInput(attrs=CONTROL),
            "phone": forms.TextInput(attrs=CONTROL),
            "country": forms.TextInput(attrs=CONTROL),
            "plan": forms.Select(attrs={"class": "form-select"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = Plan.objects.filter(is_active=True, is_public=True)
        self.fields["plan"].empty_label = _("Choose a plan")
        self.fields["plan"].required = False
        self.fields["slug"].help_text = _("Your address: <strong>%(slug)s</strong>.example.com") % {
            "slug": "&lt;name&gt;"
        }

    def clean_slug(self):
        try:
            return check_slug(self.cleaned_data["slug"])
        except SlugUnavailable as exc:
            raise forms.ValidationError(str(exc)) from exc

    def clean_admin_email(self):
        email = self.cleaned_data["admin_email"].strip().lower()
        if get_user_model().objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(_("There is already an account with that address. Sign in instead."))
        return email


class OnboardingForm(forms.Form):
    """Step two, after the email is verified: set a password and pick a look.

    This is the whole wizard. Asking a stranger for departments and bed counts before
    they have seen the system is how a signup gets abandoned -- those have their own
    screens inside, where there is context for them.
    """

    password1 = forms.CharField(
        label=_("Choose a password"),
        widget=forms.PasswordInput(attrs={**CONTROL, "autocomplete": "new-password"}),
    )
    password2 = forms.CharField(
        label=_("Repeat it"), widget=forms.PasswordInput(attrs={**CONTROL, "autocomplete": "new-password"})
    )
    palette = forms.ChoiceField(
        label=_("Colour scheme"),
        choices=builtin_choices,
        initial="clinical-teal",
        widget=forms.RadioSelect(attrs={"class": "palette-radio"}),
        help_text=_("Every screen, chart and printed report follows this. Change it any time."),
    )
    phone = forms.CharField(
        label=_("Hospital phone"), max_length=20, required=False, widget=forms.TextInput(attrs=CONTROL)
    )
    address = forms.CharField(
        label=_("Address"), required=False, widget=forms.Textarea(attrs={**CONTROL, "rows": 2})
    )
    accept_terms = forms.BooleanField(
        label=_("I accept the terms of service"),
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    def __init__(self, *args, signup=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.signup = signup

    def clean_password2(self):
        p1 = self.cleaned_data.get("password1")
        p2 = self.cleaned_data["password2"]
        if p1 and p1 != p2:
            raise forms.ValidationError(_("The two passwords are different."))
        return p2

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get("password1")
        if password:
            # Run Django's own validators, with the signup's details so the
            # similarity check has something to compare against.
            user = get_user_model()(
                email=self.signup.admin_email if self.signup else "",
                full_name=self.signup.admin_name if self.signup else "",
            )
            try:
                validate_password(password, user)
            except DjangoValidationError as exc:
                self.add_error("password1", exc)
        return cleaned


class DemoRequestForm(forms.ModelForm):
    class Meta:
        model = DemoRequest
        fields = ["name", "hospital", "email", "phone", "beds", "message"]
        widgets = {
            "name": forms.TextInput(attrs=CONTROL),
            "hospital": forms.TextInput(attrs=CONTROL),
            "email": forms.EmailInput(attrs=CONTROL),
            "phone": forms.TextInput(attrs=CONTROL),
            "beds": forms.NumberInput(attrs=CONTROL),
            "message": forms.Textarea(attrs={**CONTROL, "rows": 3}),
        }


class SlugCheckForm(forms.Form):
    """Backs the live "is this address free?" check on the signup page."""

    slug = forms.CharField(max_length=60)

    def result(self):
        raw = self.cleaned_data["slug"]
        slug = normalise_slug(raw)
        try:
            check_slug(slug)
        except SlugUnavailable as exc:
            return {"slug": slug, "available": False, "message": str(exc)}
        return {"slug": slug, "available": True, "message": str(_("That address is free."))}
