"""Forms for the platform console.

Every form that changes a hospital's commercial state is deliberately thin: it collects
input and hands it to `apps.subscriptions.services`, which is where the event log and
the tenant context are handled. A view that set `tenant.paid_until` itself would leave
no trail of who extended it or why.
"""

from django import forms
from django.contrib.auth import get_user_model, password_validation
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.subscriptions.features import MODULES, module_choices
from apps.subscriptions.models import BillingPeriod, InvoiceStatus, PaymentMethod, Plan
from apps.tenants.models import Tenant, TenantDomain

from .models import (
    APP_FILES,
    APP_MAX_MB,
    Announcement,
    AnnouncementLevel,
    AppDownload,
    PlatformIdentity,
    SupportTicket,
    TicketStatus,
)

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
        else:
            # The first administrator signs in with the contact email. A password set here lets
            # them in at once; without one they need a reset link, which needs working email.
            self.fields["admin_password"] = forms.CharField(
                label=_("Administrator's password"),
                required=False,
                strip=False,
                widget=forms.PasswordInput(attrs={**TEXT, "autocomplete": "new-password"}),
                help_text=_(
                    "For signing in with the contact email. Leave empty to send a reset link instead."
                ),
            )
            self.fields["admin_password2"] = forms.CharField(
                label=_("Password again"),
                required=False,
                strip=False,
                widget=forms.PasswordInput(attrs={**TEXT, "autocomplete": "new-password"}),
            )

    def clean(self):
        data = super().clean()
        if "admin_password" in self.fields:
            _check_passwords(self, data, "admin_password", "admin_password2")
        return data


def _check_passwords(form, data, first, second, user=None):
    one, two = data.get(first), data.get(second)
    if not one and not two:
        return
    if one != two:
        form.add_error(second, _("The two passwords are not the same."))
        return
    try:
        password_validation.validate_password(one, user)
    except forms.ValidationError as error:
        form.add_error(first, error)


class _StaffChoice(forms.ModelChoiceField):
    def label_from_instance(self, user):
        return f"{user.full_name} ({user.email})" if user.full_name else user.email


class SetPasswordForm(forms.Form):
    """A hospital's sign-in password set from the console, for when email cannot send a reset link."""

    user = _StaffChoice(label=_("Account"), queryset=None, widget=forms.Select(attrs=SELECT))
    password = forms.CharField(
        label=_("New password"),
        strip=False,
        widget=forms.PasswordInput(attrs={**TEXT, "autocomplete": "new-password"}),
        help_text=_("Tell it to the person yourself. They can change it under My profile."),
    )
    password2 = forms.CharField(
        label=_("Password again"),
        strip=False,
        widget=forms.PasswordInput(attrs={**TEXT, "autocomplete": "new-password"}),
    )

    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        staff = get_user_model().objects.filter(tenant=tenant, is_active=True).order_by("email")
        self.fields["user"].queryset = staff
        first_admin = staff.filter(roles__name="Hospital Admin").order_by("date_joined", "pk").first()
        if first_admin:
            self.fields["user"].initial = first_admin.pk

    def clean(self):
        data = super().clean()
        _check_passwords(self, data, "password", "password2", data.get("user"))
        return data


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


class PlatformIdentityForm(forms.ModelForm):
    LOGOS = ("logo", "logo_dark", "icon")

    remove_logo = forms.BooleanField(label=_("Remove this logo"), required=False)
    remove_logo_dark = forms.BooleanField(label=_("Remove this logo"), required=False)
    remove_icon = forms.BooleanField(label=_("Remove this logo"), required=False)

    class Meta:
        model = PlatformIdentity
        fields = ["site_name", "site_short_name", "tagline", "palette", "logo", "logo_dark", "icon"]
        widgets = {
            "logo": forms.FileInput(attrs={"accept": "image/png,image/jpeg,image/webp"}),
            "logo_dark": forms.FileInput(attrs={"accept": "image/png,image/jpeg,image/webp"}),
            "icon": forms.FileInput(attrs={"accept": "image/png,image/jpeg,image/webp"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)
        for name in self.LOGOS:
            self.fields[name].widget.attrs["class"] = "form-control"
            self.fields[f"remove_{name}"].widget.attrs["class"] = "form-check-input"
        # A form sent without a colour keeps the one in use rather than failing.
        self.fields["palette"].required = False

    def clean_palette(self):
        return self.cleaned_data.get("palette") or self.instance.palette

    def logo_rows(self):
        """Each logo with its current picture and its remove box, for the template."""
        return [
            {"field": self[name], "remove": self[f"remove_{name}"], "current": getattr(self.instance, name)}
            for name in self.LOGOS
        ]

    def save(self, commit=True):
        identity = super().save(commit=False)
        for name in self.LOGOS:
            if self.cleaned_data.get(f"remove_{name}") and name not in self.files:
                setattr(identity, name, None)
        if commit:
            identity.save()
        return identity


class AppDownloadForm(forms.ModelForm):
    """One app: a file to upload, or a link for one too big for the upload limit."""

    remove_file = forms.BooleanField(label=_("Remove this file"), required=False)

    class Meta:
        model = AppDownload
        fields = ["file", "link", "version", "note"]
        widgets = {"file": forms.FileInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)
        self.fields["file"].widget.attrs["class"] = "form-control"
        self.fields["file"].widget.attrs["accept"] = ",".join(APP_FILES[self.instance.kind])
        self.fields["remove_file"].widget.attrs["class"] = "form-check-input"
        self.old_file = self.instance.file.name if self.instance.file else ""
        if not self.instance.file:
            del self.fields["remove_file"]

    def clean_file(self):
        upload = self.cleaned_data.get("file")
        if not upload or "file" not in self.files:
            return upload
        allowed = APP_FILES[self.instance.kind]
        name = upload.name.lower()
        ending = next((end for end in allowed if name.endswith(end)), None)
        if ending is None:
            raise forms.ValidationError(
                _("This app has to be one of: %(kinds)s.") % {"kinds": ", ".join(allowed)}
            )
        if upload.size > APP_MAX_MB * 1024 * 1024:
            raise forms.ValidationError(
                _("Bigger than %(mb)s MB: put it somewhere else and give the link instead.")
                % {"mb": APP_MAX_MB}
            )
        start = allowed[ending]
        if start is not None:
            upload.seek(0)
            head = upload.read(len(start))
            upload.seek(0)
            if head != start:
                raise forms.ValidationError(_("The file is not the kind its name says."))
        return upload

    def clean(self):
        data = super().clean()
        keeps_file = bool(self.instance.file) and not data.get("remove_file")
        if not ("file" in self.files or keeps_file or data.get("link")):
            if data.get("version") or data.get("note"):
                raise forms.ValidationError(_("Upload the app or give a link to it."))
        return data

    def save(self, commit=True):
        row = super().save(commit=False)
        if self.cleaned_data.get("remove_file") and "file" not in self.files:
            row.file = None
        if commit:
            row.save()
            if self.old_file and self.old_file != (row.file.name if row.file else ""):
                row.file.storage.delete(self.old_file)  # an old build nobody can reach any more
        return row
