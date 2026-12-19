from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils.translation import gettext_lazy as _

from apps.masters.forms import TenantFormMixin

from . import wire
from .models import Channel, ContactChoice, Gateway, MessageTemplate, Provider

#: Which companies' ways of sending make sense on each channel.
PROVIDERS = {
    Channel.SMS: (Provider.WEB, Provider.TWILIO),
    Channel.WHATSAPP: (Provider.TWILIO, Provider.WEB),
    Channel.EMAIL: (Provider.SMTP,),
}
NEEDS = {
    Provider.SMTP: ("host", "port", "sender"),
    Provider.WEB: ("url", "fields"),
    Provider.TWILIO: ("account", "sender"),
}


class WordingForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = MessageTemplate
        fields = ["is_active", "subject", "body"]
        widgets = {"body": forms.Textarea(attrs={"rows": 5})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.channel != Channel.EMAIL:
            del self.fields["subject"]

    def save(self, commit=True):
        self.instance.changed_by = self.actor
        return super().save(commit)


class GatewayForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = Gateway
        fields = [
            "provider",
            "sender",
            "host",
            "port",
            "account",
            "secret",
            "url",
            "fields",
            "good_answer",
            "country_code",
            "is_active",
        ]
        widgets = {
            "secret": forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
            "fields": forms.Textarea(
                attrs={
                    "rows": 5,
                    "placeholder": "api_key={secret}\nsenderid={sender}\nnumber={to}\nmessage={text}",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        allowed = PROVIDERS[self.instance.channel]
        self.fields["provider"].choices = [(p.value, p.label) for p in Provider if p in allowed]
        self.had_secret = bool(self.instance.pk and self.instance.secret)
        self.before = {name: getattr(self.instance, name) for name in ("host", "url", "account", "provider")}
        self.old_secret = self.instance.secret
        wanted = {name for provider in allowed for name in NEEDS[provider]}
        for name in ("host", "port", "url", "fields", "good_answer"):
            if name not in wanted and not (name == "good_answer" and Provider.WEB in allowed):
                del self.fields[name]
        if self.instance.channel == Channel.EMAIL:
            del self.fields["country_code"]
            self.fields["port"].help_text = _("587, or 465.")
        if self.had_secret:
            self.fields["secret"].help_text = _("One is kept. Leave this empty to go on using it.")

    def clean_url(self):
        url = self.cleaned_data.get("url")
        if url:
            wire.check_url(url)
        return url

    def clean_country_code(self):
        code = (self.cleaned_data.get("country_code") or "").strip().lstrip("+")
        if not code.isdigit():
            raise ValidationError(_("Only figures, such as 880."))
        return code

    def clean(self):
        data = super().clean()
        provider = data.get("provider")
        for name in NEEDS.get(provider, ()):
            if name in self.fields and not data.get(name) and name not in self.errors:
                self.add_error(name, _("This is needed."))
        if provider == Provider.WEB and data.get("fields"):
            missing = [word for word in ("{to}", "{text}") if word not in data["fields"]]
            if missing:
                self.add_error("fields", _("Say where %(word)s goes.") % {"word": " and ".join(missing)})
        if not data.get("secret"):
            # Somebody who may change the address but was never told the key could otherwise
            # have it posted to a server of their own.
            moved = any(
                data.get(name, "") != self.before[name] for name in self.before if name in self.fields
            )
            if self.had_secret and moved:
                self.add_error("secret", _("Type it again: where it is sent to has changed."))
            elif not self.had_secret and provider == Provider.TWILIO:
                self.add_error("secret", _("This is needed."))
            data["secret"] = self.old_secret
        return data

    def save(self, commit=True):
        self.instance.changed_by = self.actor
        self.instance.checked_at = None
        return super().save(commit)


class TestForm(TenantFormMixin, forms.Form):
    to = forms.CharField(label=_("Send a test to"), max_length=254)

    def __init__(self, *args, channel, **kwargs):
        super().__init__(*args, **kwargs)
        self.channel = channel

    def clean_to(self):
        to = self.cleaned_data["to"].strip()
        if self.channel == Channel.EMAIL:
            validate_email(to)
        elif sum(letter.isdigit() for letter in to) < 8:
            raise ValidationError(_("That is not a telephone number."))
        return to


class ChoiceForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = ContactChoice
        fields = ["sms", "whatsapp", "email", "greetings"]
