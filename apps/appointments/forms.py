"""Booking forms.

The booking form deliberately does *not* trust the time it is given. It validates the
patient, doctor and branch, and then hands the time to `services.book()`, which checks
it against the slot engine behind a lock. A form that accepted any datetime would be a
way to drop an appointment into the middle of a lunch break.
"""

from django import forms
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.widgets import search_on_server
from apps.masters.forms import NoDuplicatesMixin, style
from apps.masters.models import Branch, Department
from apps.patients.models import Patient
from apps.staff.models import Doctor

from .models import AppointmentSource, WaitingListEntry


class TenantFormMixin(NoDuplicatesMixin):
    def __init__(self, *args, tenant=None, branch=None, actor=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant
        self.branch = branch
        self.actor = actor
        for field in self.fields.values():
            if isinstance(field, forms.ModelChoiceField):
                model = field.queryset.model
                queryset = model.objects.all()
                if any(f.name == "tenant" for f in model._meta.get_fields()) and tenant is not None:
                    queryset = queryset.filter(tenant=tenant)
                if hasattr(queryset, "visible"):
                    queryset = queryset.visible()
                field.queryset = queryset
                css = field.widget.attrs.get("class", "")
                if "select2" not in css:
                    field.widget.attrs["class"] = f"{css} select2".strip()
        style(self)


class BookingForm(TenantFormMixin, forms.Form):
    patient = forms.ModelChoiceField(queryset=Patient.objects.none(), label=_("Patient"))
    doctor = forms.ModelChoiceField(queryset=Doctor.objects.none(), label=_("Doctor"))
    branch = forms.ModelChoiceField(queryset=Branch.objects.none(), label=_("Branch"))
    department = forms.ModelChoiceField(
        queryset=Department.objects.none(), required=False, label=_("Department")
    )
    start_at = forms.DateTimeField(widget=forms.HiddenInput)
    source = forms.ChoiceField(
        choices=[row for row in AppointmentSource.choices if row[0] != AppointmentSource.API],
        initial=AppointmentSource.COUNTER,
        label=_("Booked"),
    )
    reason = forms.CharField(
        label=_("Reason for the visit"),
        max_length=250,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": _("e.g. chest pain for three days")}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["patient"].queryset = Patient.objects.active()
        search_on_server(
            self.fields["patient"],
            reverse("core:select2", kwargs={"key": "patient"}),
            _("Search by name, MRN or phone..."),
        )
        self.fields["doctor"].queryset = Doctor.objects.bookable()
        self.fields["branch"].queryset = Branch.objects.usable()
        self.fields["department"].queryset = Department.objects.active()
        if self.branch is not None:
            self.fields["branch"].initial = self.branch

    def clean_start_at(self):
        start = self.cleaned_data["start_at"]
        if timezone.is_naive(start):
            start = timezone.make_aware(start, timezone.get_current_timezone())
        return start


class RescheduleForm(forms.Form):
    start_at = forms.DateTimeField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label=_("Why is it moving?"),
        max_length=250,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )

    def clean_start_at(self):
        start = self.cleaned_data["start_at"]
        if timezone.is_naive(start):
            start = timezone.make_aware(start, timezone.get_current_timezone())
        return start


class CancelForm(forms.Form):
    reason = forms.CharField(
        label=_("Why is it being cancelled?"),
        max_length=250,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("e.g. patient rang to cancel")}
        ),
    )


class WaitingListForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = WaitingListEntry
        fields = ["patient", "doctor", "branch", "wanted_from", "wanted_to", "note"]
        widgets = {
            "wanted_from": forms.DateInput(attrs={"type": "date"}),
            "wanted_to": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["patient"].queryset = Patient.objects.active()
        search_on_server(
            self.fields["patient"],
            reverse("core:select2", kwargs={"key": "patient"}),
            _("Search by name, MRN or phone..."),
        )
        self.fields["doctor"].queryset = Doctor.objects.bookable()
        self.fields["branch"].queryset = Branch.objects.usable()
        if self.branch is not None and not self.instance.pk:
            self.fields["branch"].initial = self.branch

    def clean(self):
        data = super().clean()
        start, end = data.get("wanted_from"), data.get("wanted_to")
        if start and end and end < start:
            self.add_error("wanted_to", _("That is before the first day."))
        return data


class FollowUpForm(forms.Form):
    """Booking the next visit from inside the consultation."""

    start_at = forms.DateTimeField(widget=forms.HiddenInput)
    reason = forms.CharField(label=_("Note"), max_length=250, required=False)

    def clean_start_at(self):
        start = self.cleaned_data["start_at"]
        if timezone.is_naive(start):
            start = timezone.make_aware(start, timezone.get_current_timezone())
        return start
