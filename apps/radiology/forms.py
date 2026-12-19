"""Forms for asking for a study, booking it and reporting it."""

from contextlib import nullcontext

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.core.widgets import AjaxSelect
from apps.masters.forms import TenantFormMixin, style
from apps.masters.models import Branch
from apps.staff.models import Doctor

from .models import ImagingProcedure, ImagingReport, Machine, Urgency


class StudyRequestForm(TenantFormMixin, forms.Form):
    patient = forms.ModelChoiceField(
        queryset=None,
        label=_("Patient"),
        widget=AjaxSelect("/select2/patient/", _("Search by name, MRN or phone...")),
    )
    branch = forms.ModelChoiceField(queryset=None, label=_("Branch"))
    doctor = forms.ModelChoiceField(queryset=None, required=False, label=_("Referred by (ours)"))
    referred_by = forms.CharField(
        max_length=160,
        required=False,
        label=_("Referred by (outside)"),
        help_text=_("When the doctor is not one of ours."),
    )
    procedures = forms.ModelMultipleChoiceField(
        queryset=None,
        label=_("Procedures"),
        widget=forms.SelectMultiple(attrs={"class": "select2"}),
        help_text=_("Each one becomes a study of its own, with its own number."),
    )
    urgency = forms.ChoiceField(choices=Urgency.choices, initial=Urgency.ROUTINE, label=_("Urgency"))
    clinical_note = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        label=_("Clinical note"),
        help_text=_("The question the picture has to answer."),
    )

    def __init__(self, *args, **kwargs):
        from apps.patients.models import Patient

        tenant, branch = kwargs.get("tenant"), kwargs.get("branch")
        super().__init__(*args, **kwargs)
        with tenant_context(tenant) if tenant else nullcontext():
            self.fields["patient"].queryset = Patient.objects.active()
            self.fields["branch"].queryset = Branch.objects.usable()
            self.fields["doctor"].queryset = Doctor.objects.alive().select_related("user")
            self.fields["procedures"].queryset = ImagingProcedure.objects.active().select_related("modality")
        if branch is not None and not self.is_bound:
            self.fields["branch"].initial = branch.pk
        style(self)


class ScheduleForm(TenantFormMixin, forms.Form):
    when = forms.DateTimeField(
        label=_("When"),
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"],
    )
    machine = forms.ModelChoiceField(
        queryset=None, required=False, label=_("Machine"), empty_label=_("Any -- decide on the day")
    )

    def __init__(self, *args, study, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["machine"].queryset = Machine.objects.active().filter(
            modality_id=study.procedure.modality_id, branch_id=study.branch_id
        )


class ReportForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = ImagingReport
        fields = ["technique", "comparison", "findings", "impression", "is_critical"]
        widgets = {
            "technique": forms.Textarea(attrs={"rows": 2}),
            "findings": forms.Textarea(attrs={"rows": 10}),
            "impression": forms.Textarea(attrs={"rows": 4}),
        }
