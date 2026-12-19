"""Forms for the catalogue and for taking an order."""

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.core.widgets import search_on_server
from apps.masters.forms import TenantFormMixin, style
from apps.masters.models import Branch
from apps.staff.models import Doctor

from .models import (
    LabPackage,
    LabParameter,
    LabReferenceRange,
    LabTest,
    Urgency,
)


class LabTestForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = LabTest
        fields = [
            "name",
            "code",
            "short_name",
            "section",
            "service",
            "specimen",
            "container",
            "method",
            "turnaround_hours",
            "preparation",
            "is_outsourced",
            "outsourced_to",
            "report_note",
            "is_active",
        ]
        widgets = {
            "report_note": forms.Textarea(attrs={"rows": 3}),
        }


class ParameterForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = LabParameter
        fields = [
            "name",
            "code",
            "unit",
            "kind",
            "choices_csv",
            "decimals",
            "position",
            "is_heading",
            "note",
            "is_active",
        ]


class ReferenceRangeForm(TenantFormMixin, forms.ModelForm):
    """Normal for whom. The sex and age fields are the whole point of this form."""

    class Meta:
        model = LabReferenceRange
        fields = [
            "sex",
            "min_age_years",
            "max_age_years",
            "low",
            "high",
            "critical_low",
            "critical_high",
            "text_normal",
            "display",
            "is_active",
        ]


class LabOrderForm(TenantFormMixin, forms.Form):
    """Taking an order at the counter, or for a walk-in with an outside prescription."""

    patient = forms.ModelChoiceField(queryset=None, label=_("Patient"))
    branch = forms.ModelChoiceField(queryset=None, label=_("Branch"))
    doctor = forms.ModelChoiceField(queryset=None, required=False, label=_("Referred by (ours)"))
    referred_by = forms.CharField(
        max_length=160,
        required=False,
        label=_("Referred by (outside)"),
        help_text=_("When the doctor is not one of ours."),
    )
    tests = forms.ModelMultipleChoiceField(
        queryset=None,
        required=False,
        label=_("Tests"),
        widget=forms.SelectMultiple(attrs={"class": "select2", "size": 12}),
    )
    packages = forms.ModelMultipleChoiceField(
        queryset=None,
        required=False,
        label=_("Packages"),
        widget=forms.SelectMultiple(attrs={"class": "select2"}),
    )
    urgency = forms.ChoiceField(choices=Urgency.choices, initial=Urgency.ROUTINE, label=_("Urgency"))
    clinical_note = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
        label=_("Clinical note"),
        help_text=_("Why the test was asked for. A pathologist reads this."),
    )

    def __init__(self, *args, **kwargs):
        from apps.patients.models import Patient

        tenant = kwargs.get("tenant")
        branch = kwargs.get("branch")
        super().__init__(*args, **kwargs)
        with tenant_context(tenant) if tenant else _nullcontext():
            self.fields["patient"].queryset = Patient.objects.active()
            self.fields["branch"].queryset = Branch.objects.usable()
            self.fields["doctor"].queryset = Doctor.objects.alive().select_related("user")
            self.fields["tests"].queryset = LabTest.objects.active().select_related("section")
            self.fields["packages"].queryset = LabPackage.objects.active()
        if branch is not None and not self.is_bound:
            self.fields["branch"].initial = branch.pk
        search_on_server(self.fields["patient"], "/select2/patient/", _("Search by name, MRN or phone..."))
        style(self)

    def clean(self):
        data = super().clean()
        if not data.get("tests") and not data.get("packages"):
            raise forms.ValidationError(_("Choose at least one test or a package."))
        return data


class _nullcontext:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False
