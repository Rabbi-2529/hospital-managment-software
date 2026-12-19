from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.masters.forms import TenantFormMixin
from apps.notifications import wire

from . import hooks
from .events import EVENTS
from .models import Webhook
from .scopes import SCOPES, scopes_for


class KeyForm(TenantFormMixin, forms.Form):
    name = forms.CharField(
        label=_("What it is for"),
        max_length=80,
        help_text=_("One key for each system, so that you can switch off one and not the others."),
        widget=forms.TextInput(attrs={"placeholder": _("e.g. Accounts package")}),
    )
    expires_on = forms.DateField(
        label=_("Last day"),
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
        help_text=_("Left empty, it works until it is switched off."),
    )
    scopes = forms.MultipleChoiceField(
        label=_("It may"),
        widget=forms.CheckboxSelectMultiple,
        error_messages={"required": _("Tick at least one.")},
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["scopes"].choices = [(name, SCOPES[name].label) for name in scopes_for(self.actor)]

    def clean_expires_on(self):
        day = self.cleaned_data["expires_on"]
        if day and day < timezone.localdate():
            raise ValidationError(_("That day has gone."))
        return day


class WebhookForm(TenantFormMixin, forms.ModelForm):
    events = forms.MultipleChoiceField(
        label=_("Tell it when"),
        widget=forms.CheckboxSelectMultiple,
        choices=[(name, event.label) for name, event in EVENTS.items()],
        error_messages={"required": _("Tick at least one.")},
    )

    class Meta:
        model = Webhook
        fields = ["name", "url", "is_active", "events"]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": _("e.g. Reminder service")}),
            "url": forms.URLInput(attrs={"placeholder": "https://example.com/hooks/hospital"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["url"].assume_scheme = "https"
        if not self.instance.pk:
            del self.fields["is_active"]

    def clean_url(self):
        url = self.cleaned_data["url"]
        wire.check_url(url)
        return url

    def save(self, commit=True):
        hook = self.instance
        if not hook.pk:
            hook.secret, hook.created_by = hooks.new_secret(), self.actor
        if {"url", "is_active"} & set(self.changed_data):
            hook.failing_since = None  # a fresh start for a new address, or one switched on again
        return super().save(commit)
