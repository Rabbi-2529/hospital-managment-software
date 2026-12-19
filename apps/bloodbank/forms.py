"""Forms for the donor's chair, the bench and the ward."""

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.widgets import AjaxSelect
from apps.masters.forms import TenantFormMixin
from apps.patients.models import Patient

from .models import GROUPS, BloodComponent, BloodUnit, Camp, Donation, Donor, Screening, TestResult, Urgency

DATE = {"widget": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}
CHOOSE = ("", "---------")


def moment():
    return {
        "widget": forms.DateTimeInput(
            attrs={"type": "datetime-local", "class": "form-control"}, format="%Y-%m-%dT%H:%M"
        ),
        "input_formats": ["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"],
    }


def patient_picker():
    return AjaxSelect("/select2/patient/", _("Find a patient by name, MRN or phone..."))


class BankForm(TenantFormMixin, forms.Form):
    """Pickers are filled when the form is made, with a hospital active."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        sources = {
            "patient": lambda: Patient.objects.all(),
            "for_patient": lambda: Patient.objects.all(),
            "component": lambda: BloodComponent.objects.active(),
            "camp": lambda: Camp.objects.filter(on_date__lte=timezone.localdate()),
        }
        for name, source in sources.items():
            if name in self.fields:
                self.fields[name].queryset = source()


class DonorForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = Donor
        fields = [
            "full_name",
            "gender",
            "date_of_birth",
            "blood_group",
            "phone",
            "nid",
            "address",
            "may_call",
        ]
        widgets = {"date_of_birth": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def clean_date_of_birth(self):
        born = self.cleaned_data["date_of_birth"]
        if born > timezone.localdate():
            raise forms.ValidationError(_("That is in the future."))
        return born


class DeferForm(BankForm):
    reason = forms.CharField(label=_("Why"), max_length=200)
    until = forms.DateField(
        label=_("Not before"), required=False, help_text=_("Blank means they may never give again."), **DATE
    )


class ReasonForm(BankForm):
    reason = forms.CharField(label=_("Why"), max_length=200)


class DonationForm(BankForm):
    taken_at = forms.DateTimeField(label=_("Taken"), **moment())
    weight = forms.DecimalField(
        label=_("Weight (kg)"), min_value=20, max_value=250, max_digits=5, decimal_places=1
    )
    haemoglobin = forms.DecimalField(
        label=_("Haemoglobin (g/dL)"), min_value=3, max_value=25, max_digits=4, decimal_places=1
    )
    blood_pressure = forms.CharField(label=_("Blood pressure"), required=False, max_length=15)
    volume = forms.IntegerField(label=_("Volume (ml)"), min_value=100, max_value=550, initial=450)
    kind = forms.ChoiceField(label=_("Kind"), choices=Donation._meta.get_field("kind").choices)
    for_patient = forms.ModelChoiceField(
        queryset=None,
        required=False,
        label=_("For which patient"),
        widget=patient_picker(),
        help_text=_("Only when it replaces blood for somebody."),
    )
    camp = forms.ModelChoiceField(queryset=None, required=False, label=_("At a camp"))
    note = forms.CharField(label=_("Note"), required=False, max_length=200)


class ScreeningForm(BankForm):
    """Every test starts empty, so nobody saves "clear" for one that was not read."""

    blood_group = forms.ChoiceField(label=_("Blood group"), choices=[CHOOSE, *GROUPS])
    note = forms.CharField(label=_("Note"), required=False, max_length=200)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, (label, _forever) in Screening.TESTS.items():
            self.fields[name] = forms.ChoiceField(label=label, choices=[CHOOSE, *TestResult.choices])
            self.fields[name].widget.attrs["class"] = "form-select"
        self.order_fields(["blood_group", *Screening.TESTS, "note"])


class SeparateForm(BankForm):
    """A box for each component the bank makes. Blank means none was made."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.components = {f"part_{row.pk}": row for row in BloodComponent.objects.active()}
        for name, component in self.components.items():
            self.fields[name] = forms.IntegerField(
                label=_("%(what)s (ml)") % {"what": component}, required=False, min_value=1, max_value=600
            )
            self.fields[name].widget.attrs["class"] = "form-control"

    def clean(self):
        data = super().clean()
        return {
            "parts": [
                (component, data[name]) for name, component in self.components.items() if data.get(name)
            ]
        }


class CampForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = Camp
        fields = ["branch", "name", "place", "on_date", "organiser", "contact", "target", "note"]
        widgets = {
            "on_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "note": forms.Textarea(attrs={"rows": 2}),
        }


class ReceiveForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = BloodUnit
        fields = [
            "came_from",
            "their_number",
            "component",
            "blood_group",
            "volume",
            "collected_on",
            "expires_on",
        ]
        widgets = {
            "collected_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "expires_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["component"].queryset = BloodComponent.objects.active()
        self.fields["came_from"].required = True
        self.fields["blood_group"].required = True


# -------------------------------------------------------------------- requests


class AskForm(BankForm):
    patient = forms.ModelChoiceField(queryset=None, label=_("Patient"), widget=patient_picker())
    component = forms.ModelChoiceField(queryset=None, label=_("What"))
    units = forms.IntegerField(label=_("How many bags"), min_value=1, max_value=40, initial=1)
    urgency = forms.ChoiceField(label=_("How soon"), choices=Urgency.choices, initial=Urgency.ROUTINE)
    needed_by = forms.DateTimeField(label=_("Needed by"), required=False, **moment())
    reason = forms.CharField(
        label=_("Why it is needed"),
        max_length=200,
        help_text=_("The diagnosis or the operation, and the Hb."),
    )


class GroupForm(BankForm):
    blood_group = forms.ChoiceField(label=_("Group on this sample"), choices=[CHOOSE, *GROUPS])


class UnitChoice(forms.ModelChoiceField):
    def label_from_instance(self, unit):
        return f"{unit} -- {unit.expires_on:%d %b %Y}"


class UnitForm(BankForm):
    """Picks one of `units`. What is posted is checked against what was offered."""

    unit = UnitChoice(queryset=None, label=_("Unit"))

    def __init__(self, *args, units=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["unit"].queryset = BloodUnit.objects.filter(
            pk__in=[unit.pk for unit in units]
        ).select_related("component")


class MatchForm(UnitForm):
    compatible = forms.ChoiceField(
        label=_("Result"), choices=[CHOOSE, ("yes", _("Compatible")), ("no", _("Not compatible"))]
    )
    note = forms.CharField(label=_("Note"), required=False, max_length=200)

    def clean_compatible(self):
        return self.cleaned_data["compatible"] == "yes"


class ShelfForm(UnitForm):
    """Straight off the shelf: plasma and platelets, or red cells that cannot wait."""

    unmatched_reason = forms.CharField(
        label=_("Why it cannot wait for the cross-match"),
        max_length=200,
        help_text=_("And the doctor who decided."),
    )
    taken_by = forms.CharField(label=_("Taken by"), max_length=120)

    def __init__(self, *args, needs_reason=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not needs_reason:
            del self.fields["unmatched_reason"]


class BringBackForm(BankForm):
    reason = forms.CharField(label=_("Why it came back"), max_length=200)
    kept_cold = forms.BooleanField(
        label=_("Never opened, and kept cold the whole time"),
        required=False,
        help_text=_("Otherwise it is discarded."),
    )


class ReactionForm(BankForm):
    reaction = forms.CharField(
        label=_("What happened"), max_length=250, widget=forms.Textarea(attrs={"rows": 2})
    )
