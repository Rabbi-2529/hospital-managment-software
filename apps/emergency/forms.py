"""Forms for the emergency desk, triage and the medico-legal case."""

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.core.widgets import AjaxSelect
from apps.ipd.forms import LOCAL_FORMATS, DeathForm, WardFormMixin, _local_input
from apps.masters.forms import TenantFormMixin
from apps.patients.models import Gender, Patient
from apps.staff.models import Doctor

from .models import Arrival, Disposition, Level, MedicoLegalCase


class ArrivalForm(TenantFormMixin, forms.Form):
    complaint = forms.CharField(max_length=250, label=_("What is wrong"))
    level = forms.TypedChoiceField(
        choices=[("", _("Not triaged yet")), *Level.choices],
        coerce=int,
        empty_value=None,
        required=False,
        label=_("Level"),
        help_text=_("Leave it if a nurse will triage them."),
    )
    patient = forms.ModelChoiceField(
        queryset=None,
        required=False,
        label=_("Been here before?"),
        widget=AjaxSelect("/select2/patient/", _("Search by name, MRN or phone...")),
    )
    full_name = forms.CharField(
        required=False, max_length=150, label=_("Name"), help_text=_("Leave it blank if nobody knows.")
    )
    gender = forms.ChoiceField(choices=[("", "---------"), *Gender.choices], required=False, label=_("Sex"))
    age_years = forms.IntegerField(required=False, min_value=0, max_value=130, label=_("Age, roughly"))
    phone = forms.CharField(required=False, max_length=20, label=_("Phone"))
    arrival = forms.ChoiceField(choices=Arrival.choices, label=_("How they came"))
    ambulance_no = forms.CharField(required=False, max_length=40, label=_("Ambulance number"))
    brought_by = forms.CharField(required=False, max_length=150, label=_("Brought by"))
    brought_by_phone = forms.CharField(required=False, max_length=30, label=_("Their phone"))
    is_mlc = forms.BooleanField(
        required=False,
        label=_("Medico-legal"),
        help_text=_("An injury, poisoning or death the police must know of."),
    )

    URGENT = ("complaint", "level", "is_mlc")
    WHO = ("patient", "full_name", "gender", "age_years", "phone")
    HOW = ("arrival", "ambulance_no", "brought_by", "brought_by_phone")

    def __init__(self, *args, may_triage=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["patient"].queryset = Patient.objects.active()
        if not may_triage:
            del self.fields["level"]

    def _group(self, *groups):
        return [(title, [self[name] for name in names if name in self.fields]) for title, names in groups]

    @property
    def left(self):
        return self._group((_("Right now"), self.URGENT), (_("How they came"), self.HOW))

    @property
    def right(self):
        return self._group((_("Who"), self.WHO))


class TriageForm(forms.Form):
    level = forms.TypedChoiceField(choices=Level.choices, coerce=int, label=_("Level"))
    reason = forms.CharField(max_length=250, required=False, label=_("Why"))


class SeeForm(WardFormMixin, forms.Form):
    doctor = forms.ModelChoiceField(queryset=Doctor.objects.none(), label=_("Doctor"))


class LeaveForm(TenantFormMixin, forms.Form):
    HERE = (
        Disposition.DISCHARGED,
        Disposition.REFERRED,
        Disposition.AGAINST_ADVICE,
        Disposition.UNSEEN,
    )
    disposition = forms.ChoiceField(choices=[(d.value, d.label) for d in HERE], label=_("How they left"))
    note = forms.CharField(max_length=250, required=False, label=_("Advice, or where to"))


class VisitDeathForm(DeathForm):
    brought_dead = forms.BooleanField(
        required=False, label=_("Brought dead"), help_text=_("They had died before they reached here.")
    )


class CaseForm(TenantFormMixin, forms.ModelForm):
    happened_at = forms.DateTimeField(
        required=False, label=_("When it happened"), widget=_local_input(), input_formats=LOCAL_FORMATS
    )
    informed_at = forms.DateTimeField(
        required=False, label=_("Police told"), widget=_local_input(), input_formats=LOCAL_FORMATS
    )

    class Meta:
        model = MedicoLegalCase
        fields = [*MedicoLegalCase.MEDICAL, *MedicoLegalCase.POLICE]
        widgets = {
            "account": forms.Textarea(attrs={"rows": 3}),
            "injuries": forms.Textarea(attrs={"rows": 5}),
            "opinion": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.is_signed:
            for name in MedicoLegalCase.MEDICAL:
                del self.fields[name]

    @property
    def medical_fields(self):
        return [self[name] for name in MedicoLegalCase.MEDICAL if name in self.fields]

    @property
    def police_fields(self):
        return [self[name] for name in MedicoLegalCase.POLICE]
