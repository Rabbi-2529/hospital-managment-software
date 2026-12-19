"""Forms for the platform console.

Every form that changes a hospital's commercial state is deliberately thin: it collects
input and hands it to `apps.subscriptions.services`, which is where the event log and
the tenant context are handled. A view that set `tenant.paid_until` itself would leave
no trail of who extended it or why.
"""

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.subscriptions.features import MODULES, module_choices
from apps.subscriptions.models import BillingPeriod, InvoiceStatus, PaymentMethod, Plan
from apps.tenants.models import Tenant, TenantDomain

from .models import Announcement, AnnouncementLevel, SupportTicket, TicketStatus

TEXT = {"class": "form-control"}
SELECT = {"class": "form-select"}


def _style(form):
    for field in form.fields.values():
        widget = field.widget
        if isinstance(widget, forms.CheckboxInput):
            widget.attrs.setdefault("class", "form-check-input")
        elif isinstance(widget, forms.CheckboxSelectMultiple):
            widget.attrs.setdefault("class", "form-check-input")
        elif isinstance(widget, forms.Select):
            widget.attrs.setdefault("class", "form-select")
        elif isinstance(widget, forms.DateInput):
            widget.attrs.setdefault("class", "form-control")
            widget.attrs.setdefault("type", "date")
        else:
            widget.attrs.setdefault("class", "form-control")


class PlanForm(forms.ModelForm):
    """The price list. `modules` is a JSON list on the model, checkboxes here."""

    modules = forms.MultipleChoiceField(
        choices=module_choices,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label=_("Modules included"),
        help_text=_("A hospital can still be given a module individually on its own page."),
    )

    class Meta:
        model = Plan
        fields = [
            "name",
            "slug",
            "tagline",
            "description",
            "price",
            "currency",
            "period",
            "trial_days",
            "max_branches",
            "max_users",
            "max_beds",
            "max_patients",
            "storage_mb",
            "is_public",
            "is_active",
            "is_featured",
            "sort_order",
        ]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "period": forms.Select(choices=BillingPeriod.choices),
        }

    GROUPS = (
        (_("Plan"), ["name", "slug", "tagline", "description"]),
        (_("Price"), ["price", "currency", "period", "trial_days"]),
        (_("Limits"), ["max_branches", "max_users", "max_beds", "max_patients", "storage_mb"]),
        (_("Visibility"), ["is_public", "is_active", "is_featured", "sort_order"]),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)
        if self.instance and self.instance.pk:
            self.fields["modules"].initial = self.instance.modules or []

    def save(self, commit=True):
        plan = super().save(commit=False)
        plan.modules = self.cleaned_data.get("modules") or []
        if commit:
            plan.save()
        return plan


class TenantForm(forms.ModelForm):
    """Hospital identity. Commercial state is changed through the action forms below."""

    class Meta:
        model = Tenant
        fields = ["name", "slug", "email", "phone", "address", "plan"]
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)
        self.fields["plan"].queryset = Plan.objects.filter(is_active=True)
        self.fields["plan"].empty_label = _("No plan yet")
        if self.instance and self.instance.pk:
            # Changing a slug moves the media folder and breaks every stored file path.
            self.fields["slug"].disabled = True
            self.fields["slug"].help_text = _("Fixed once the hospital exists.")


class SuspendForm(forms.Form):
    reason = forms.CharField(
        label=_("Reason"),
        max_length=200,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": _("Shown to the hospital")}),
        help_text=_("The hospital sees this on its locked screen, so write it for them."),
    )


class ReactivateForm(forms.Form):
    note = forms.CharField(
        label=_("Note"), max_length=200, required=False, widget=forms.TextInput(attrs=TEXT)
    )


class ChangePlanForm(forms.Form):
    plan = forms.ModelChoiceField(
        label=_("Plan"), queryset=Plan.objects.none(), widget=forms.Select(attrs=SELECT)
    )
    note = forms.CharField(
        label=_("Note"), max_length=200, required=False, widget=forms.TextInput(attrs=TEXT)
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = Plan.objects.filter(is_active=True)


class ExtendForm(forms.Form):
    """Either a number of days or an explicit date, not both."""

    days = forms.IntegerField(
        label=_("Extend by (days)"),
        required=False,
        min_value=1,
        max_value=3650,
        widget=forms.NumberInput(attrs=TEXT),
    )
    until = forms.DateField(
        label=_("...or paid until"),
        required=False,
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    note = forms.CharField(
        label=_("Note"), max_length=200, required=False, widget=forms.TextInput(attrs=TEXT)
    )

    def clean(self):
        cleaned = super().clean()
        days, until = cleaned.get("days"), cleaned.get("until")
        if not days and not until:
            raise forms.ValidationError(_("Give either a number of days or a date."))
        if days and until:
            raise forms.ValidationError(_("Give one or the other, not both."))
        if until and until < timezone.localdate():
            raise forms.ValidationError({"until": _("That date has already passed.")})
        return cleaned


class InvoiceForm(forms.Form):
    plan = forms.ModelChoiceField(
        label=_("Plan"), queryset=Plan.objects.none(), widget=forms.Select(attrs=SELECT)
    )
    period_start = forms.DateField(
        label=_("Period from"), widget=forms.DateInput(attrs={"class": "form-control", "type": "date"})
    )
    period_end = forms.DateField(
        label=_("Period to"), widget=forms.DateInput(attrs={"class": "form-control", "type": "date"})
    )
    amount = forms.DecimalField(
        label=_("Amount"), max_digits=12, decimal_places=2, widget=forms.NumberInput(attrs=TEXT)
    )
    discount = forms.DecimalField(
        label=_("Discount"),
        max_digits=12,
        decimal_places=2,
        required=False,
        initial=0,
        widget=forms.NumberInput(attrs=TEXT),
    )
    tax = forms.DecimalField(
        label=_("Tax"),
        max_digits=12,
        decimal_places=2,
        required=False,
        initial=0,
        widget=forms.NumberInput(attrs=TEXT),
    )
    due_in_days = forms.IntegerField(
        label=_("Due in (days)"), initial=7, min_value=0, widget=forms.NumberInput(attrs=TEXT)
    )
    status = forms.ChoiceField(
        label=_("Status"),
        choices=[(InvoiceStatus.DRAFT, _("Draft")), (InvoiceStatus.SENT, _("Send now"))],
        initial=InvoiceStatus.SENT,
        widget=forms.Select(attrs=SELECT),
    )
    note = forms.CharField(
        label=_("Note"), required=False, widget=forms.Textarea(attrs={"class": "form-control", "rows": 2})
    )

    def __init__(self, *args, tenant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = Plan.objects.all()
        if tenant is not None and tenant.plan:
            self.fields["plan"].initial = tenant.plan
            self.fields["amount"].initial = tenant.plan.price

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("period_start"), cleaned.get("period_end")
        if start and end and end <= start:
            raise forms.ValidationError({"period_end": _("The period must end after it starts.")})
        return cleaned


class PaymentForm(forms.Form):
    amount = forms.DecimalField(
        label=_("Amount"), max_digits=12, decimal_places=2, widget=forms.NumberInput(attrs=TEXT)
    )
    method = forms.ChoiceField(
        label=_("Method"), choices=PaymentMethod.choices, widget=forms.Select(attrs=SELECT)
    )
    paid_on = forms.DateField(
        label=_("Paid on"),
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    reference = forms.CharField(
        label=_("Reference"), max_length=80, required=False, widget=forms.TextInput(attrs=TEXT)
    )
    note = forms.CharField(
        label=_("Note"), max_length=200, required=False, widget=forms.TextInput(attrs=TEXT)
    )

    def __init__(self, *args, invoice=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.invoice = invoice
        if invoice is not None:
            self.fields["amount"].initial = invoice.balance

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount <= 0:
            raise forms.ValidationError(_("A payment has to be more than nothing."))
        if self.invoice is not None and amount > self.invoice.balance:
            raise forms.ValidationError(
                _("That is more than the %(balance)s outstanding.") % {"balance": self.invoice.balance}
            )
        return amount


class ImpersonateForm(forms.Form):
    """Asking why is the point: the answer is written into the audit record."""

    reason = forms.CharField(
        label=_("Why are you viewing this hospital?"),
        max_length=200,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("e.g. Ticket #412 -- lab report blank")}
        ),
        help_text=_("Recorded against your name, and visible to the hospital."),
    )


class FeatureOverrideForm(forms.Form):
    """Tri-state per module: follow the plan, force on, force off."""

    CHOICES = [("", _("Follow the plan")), ("on", _("Always on")), ("off", _("Always off"))]

    def __init__(self, *args, tenant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant
        overrides = (tenant.feature_overrides or {}) if tenant else {}
        for key, (label, description) in MODULES.items():
            current = overrides.get(key)
            self.fields[f"module_{key}"] = forms.ChoiceField(
                label=label,
                choices=self.CHOICES,
                required=False,
                initial="" if current is None else ("on" if current else "off"),
                widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
                help_text=description,
            )

    def overrides(self):
        """{module_key: True | False | None} as chosen."""
        out = {}
        for key in MODULES:
            value = self.cleaned_data.get(f"module_{key}", "")
            out[key] = None if value == "" else (value == "on")
        return out


class AnnouncementForm(forms.ModelForm):
    class Meta:
        model = Announcement
        fields = [
            "title",
            "body",
            "level",
            "is_maintenance",
            "starts_at",
            "ends_at",
            "is_published",
            "tenants",
        ]
        widgets = {
            "body": forms.Textarea(attrs={"rows": 4}),
            "starts_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "ends_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "level": forms.Select(choices=AnnouncementLevel.choices),
            "tenants": forms.SelectMultiple(
                attrs={"class": "select2", "data-placeholder": _("Every hospital")}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)
        self.fields["tenants"].required = False
        self.fields["tenants"].queryset = Tenant.objects.order_by("name")
        for name in ("starts_at", "ends_at"):
            self.fields[name].input_formats = ["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"]


class TicketReplyForm(forms.Form):
    body = forms.CharField(
        label=_("Reply"), widget=forms.Textarea(attrs={"class": "form-control", "rows": 4})
    )
    is_internal = forms.BooleanField(
        label=_("Internal note (the hospital will not see this)"),
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    status = forms.ChoiceField(
        label=_("Set status to"),
        choices=TicketStatus.choices,
        required=False,
        widget=forms.Select(attrs=SELECT),
    )

    def __init__(self, *args, ticket=None, **kwargs):
        super().__init__(*args, **kwargs)
        if ticket is not None:
            self.fields["status"].initial = ticket.status


class TicketAssignForm(forms.ModelForm):
    class Meta:
        model = SupportTicket
        fields = ["assigned_to", "priority", "status"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)
        from django.contrib.auth import get_user_model

        self.fields["assigned_to"].queryset = get_user_model().objects.filter(
            is_platform_staff=True, is_active=True
        )
        self.fields["assigned_to"].required = False


class DomainForm(forms.ModelForm):
    class Meta:
        model = TenantDomain
        fields = ["hostname", "is_primary", "is_verified"]

    def __init__(self, *args, tenant=None, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)
        self.tenant = tenant

    def clean_hostname(self):
        host = (self.cleaned_data["hostname"] or "").strip().lower().rstrip(".")
        if not host:
            raise forms.ValidationError(_("Give a hostname."))
        existing = TenantDomain.objects.filter(hostname=host)
        if self.instance and self.instance.pk:
            existing = existing.exclude(pk=self.instance.pk)
        if existing.exists():
            raise forms.ValidationError(_("Another hospital already uses that hostname."))
        return host
