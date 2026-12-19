"""Forms for the control room and the garage."""

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.widgets import AjaxSelect
from apps.masters.forms import TenantFormMixin
from apps.patients.models import Patient

from .models import Ambulance, Driver, Trip, UpkeepKind

DATE = {"widget": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}
MONEY = {"max_digits": 14, "decimal_places": 2, "min_value": 0}


def patient_picker():
    return AjaxSelect("/select2/patient/", _("Find a patient by name, MRN or phone..."))


class FleetForm(TenantFormMixin, forms.Form):
    """Pickers are filled when the form is made, with a hospital active."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        sources = {
            "patient": lambda: Patient.objects.all(),
            "driver": lambda: Driver.objects.active(),
            "ambulance": lambda: Ambulance.objects.active(),
        }
        for name, source in sources.items():
            if name in self.fields:
                self.fields[name].queryset = source()


class TripForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = Trip
        fields = [
            "kind",
            "is_urgent",
            "patient",
            "caller",
            "caller_phone",
            "from_place",
            "to_place",
            "wanted_at",
            "minutes",
            "ambulance",
            "note",
        ]
        widgets = {
            "wanted_at": forms.DateTimeInput(
                attrs={"type": "datetime-local", "class": "form-control"}, format="%Y-%m-%dT%H:%M"
            ),
            "patient": patient_picker(),
        }
        help_texts = {
            "patient": _("Leave empty if nobody knows yet. It can be filled in when they are back."),
            "ambulance": _("Can wait until it leaves."),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["wanted_at"].input_formats = ["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"]
        self.fields["ambulance"].queryset = Ambulance.objects.active()


class SendForm(FleetForm):
    ambulance = forms.ModelChoiceField(queryset=None, label=_("Ambulance"))
    driver = forms.ModelChoiceField(queryset=None, label=_("Driver"))
    attendant = forms.CharField(label=_("Nurse or helper with them"), required=False, max_length=120)
    km_out = forms.IntegerField(
        label=_("Odometer (km)"),
        required=False,
        min_value=0,
        max_value=9_999_999,
        help_text=_("Blank uses what it read the last time."),
    )


class FinishForm(FleetForm):
    km_in = forms.IntegerField(label=_("Odometer (km)"), min_value=0, max_value=9_999_999)
    waiting_minutes = forms.IntegerField(
        label=_("Waiting (minutes)"), required=False, min_value=0, max_value=4320
    )
    charge = forms.DecimalField(
        label=_("Charge"),
        required=False,
        help_text=_("Blank works it out from the vehicle's rates."),
        **MONEY,
    )
    charge_note = forms.CharField(
        label=_("Why that charge"), required=False, max_length=200, help_text=_("Only if you typed one.")
    )
    patient = forms.ModelChoiceField(
        queryset=None, required=False, label=_("Who it was"), widget=patient_picker()
    )

    def __init__(self, *args, has_patient=False, **kwargs):
        super().__init__(*args, **kwargs)
        if has_patient:
            del self.fields["patient"]


class NamePatientForm(FleetForm):
    patient = forms.ModelChoiceField(queryset=None, label=_("Patient"), widget=patient_picker())


class ReasonForm(FleetForm):
    reason = forms.CharField(label=_("Why"), max_length=200)


class FuelForm(FleetForm):
    filled_on = forms.DateField(label=_("Date"), initial=timezone.localdate, **DATE)
    odometer = forms.IntegerField(label=_("Odometer (km)"), min_value=0, max_value=9_999_999)
    litres = forms.DecimalField(label=_("Litres"), min_value=0, max_digits=7, decimal_places=2)
    amount = forms.DecimalField(label=_("Paid"), **MONEY)
    driver = forms.ModelChoiceField(queryset=None, required=False, label=_("Driver"))
    receipt_no = forms.CharField(label=_("Receipt number"), required=False, max_length=40)


class OffRoadForm(FleetForm):
    kind = forms.ChoiceField(label=_("Kind"), choices=UpkeepKind.choices)
    what = forms.CharField(label=_("What is wrong, or what is due"), max_length=200)
    garage = forms.CharField(label=_("Where"), required=False, max_length=120)
    started_on = forms.DateField(label=_("From"), initial=timezone.localdate, **DATE)


class BackForm(FleetForm):
    finished_on = forms.DateField(label=_("Back on"), initial=timezone.localdate, **DATE)
    done = forms.CharField(label=_("What was done"), max_length=250)
    cost = forms.DecimalField(label=_("Cost"), initial=0, **MONEY)
    next_on = forms.DateField(label=_("Next service by"), required=False, **DATE)
    next_km = forms.IntegerField(label=_("or at (km)"), required=False, min_value=0, max_value=9_999_999)
