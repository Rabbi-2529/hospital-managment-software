from django import forms
from django.utils.translation import gettext_lazy as _

from apps.masters.forms import TenantFormMixin, style
from apps.masters.models import PaymentKind, PaymentMode
from apps.notifications.models import ContactChoice
from apps.patients.models import Patient

from .models import PortalSetting, Relation

OWN = [(Relation.SELF.value, _("Me")), (Relation.CHILD.value, _("My child, under 18"))]


class PlainForm(forms.Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style(self)


def contact_box(help_text=""):
    return forms.CharField(
        label=_("Telephone or email"),
        max_length=254,
        help_text=help_text,
        widget=forms.TextInput(attrs={"autocomplete": "username"}),
    )


def password_box(label, *, new=False):
    return forms.CharField(
        label=label,
        max_length=128,
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password" if new else "current-password"}),
        help_text=_("Ten characters or more.") if new else "",
    )


class SignInForm(PlainForm):
    contact = contact_box()
    password = password_box(_("Password"))


class JoinForm(PlainForm):
    full_name = forms.CharField(
        label=_("Your name"), max_length=150, widget=forms.TextInput(attrs={"autocomplete": "name"})
    )
    contact = contact_box(
        _("We send a code to it. Use the one the hospital has for you if you have been here before.")
    )
    password = password_box(_("Choose a password"), new=True)


class InvitedJoinForm(JoinForm):
    """For a hospital where nobody makes an account without having been to the desk."""

    invite = forms.CharField(
        label=_("Code from the front desk"),
        max_length=12,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )
    field_order = ["invite", "full_name", "contact", "password"]


class CodeForm(PlainForm):
    code = forms.CharField(
        label=_("The six figures we sent you"),
        max_length=10,
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code"}),
    )


class ForgotForm(PlainForm):
    contact = contact_box()


class ResetForm(CodeForm):
    password = password_box(_("New password"), new=True)


class BornForm(PlainForm):
    date_of_birth = forms.DateField(
        label=_("Date of birth"), widget=forms.DateInput(attrs={"type": "date", "autocomplete": "off"})
    )


class ClaimForm(BornForm):
    relation = forms.ChoiceField(label=_("Who is it"), choices=OWN)
    mrn = forms.CharField(
        label=_("Patient number"), max_length=30, help_text=_("It is on the patient card and on every bill.")
    )
    field_order = ["relation", "mrn", "date_of_birth"]


class NewPatientForm(BornForm):
    relation = forms.ChoiceField(label=_("Who is it"), choices=OWN)
    full_name = forms.CharField(label=_("Full name"), max_length=150)
    gender = forms.ChoiceField(label=_("Sex"), choices=Patient._meta.get_field("gender").choices)
    field_order = ["relation", "full_name", "gender", "date_of_birth"]


class InviteCodeForm(PlainForm):
    code = forms.CharField(
        label=_("Code from the front desk"),
        max_length=12,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )


class AddressForm(TenantFormMixin, forms.ModelForm):
    """What a patient may put right on their own record. Never who they are."""

    class Meta:
        model = Patient
        fields = ["alt_phone", "address", "city", "district", "postcode"]
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}


class ChoicesForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = ContactChoice
        fields = ["sms", "whatsapp", "email", "greetings"]


class PasswordForm(PlainForm):
    old = password_box(_("Password now"))
    password = password_box(_("New password"), new=True)


# ------------------------------------------------------------------ for the staff


class SettingForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = PortalSetting
        fields = [
            "is_open",
            "allow_joining",
            "allow_booking",
            "days_ahead",
            "most_open",
            "cancel_hours",
            "show_critical",
            "welcome",
            "pay_by",
            "pay_live",
            "pay_account",
            "pay_secret",
            "pay_mode",
            "currency",
        ]
        widgets = {
            "welcome": forms.Textarea(attrs={"rows": 3}),
            "pay_secret": forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["pay_mode"].queryset = PaymentMode.objects.filter(is_active=True).exclude(
            kind__in=(PaymentKind.CREDIT, PaymentKind.CASH)
        )
        self.old_secret = self.instance.pay_secret
        self.old_way = (self.instance.pay_by, self.instance.pay_live)
        self.fields["pay_account"].help_text = _("For SSLCommerz.")
        if self.old_secret:
            self.fields["pay_secret"].help_text = _("One is kept. Leave this empty to go on using it.")

    def clean_currency(self):
        code = (self.cleaned_data.get("currency") or "").strip().upper()
        if len(code) != 3 or not code.isalpha():
            raise forms.ValidationError(_("Three letters, such as BDT."))
        return code

    def clean(self):
        data = super().clean()
        pay_by = data.get("pay_by")
        if pay_by:
            if not data.get("pay_secret"):
                if not self.old_secret:
                    self.add_error("pay_secret", _("This is needed."))
                elif (pay_by, data.get("pay_live")) != self.old_way:
                    self.add_error("pay_secret", _("Enter the one that goes with this choice."))
            if pay_by == "sslcommerz" and not data.get("pay_account"):
                self.add_error("pay_account", _("This is needed."))
            if not data.get("pay_mode"):
                self.add_error("pay_mode", _("Choose how these payments show on receipts."))
        data["pay_secret"] = data.get("pay_secret") or self.old_secret
        return data

    def save(self, commit=True):
        self.instance.changed_by = self.actor
        return super().save(commit)


class InviteForm(TenantFormMixin, forms.Form):
    relation = forms.ChoiceField(label=_("Who is asking"), choices=Relation.choices)
