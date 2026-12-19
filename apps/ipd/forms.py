"""Forms for the desk, the ward and the discharge."""

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.widgets import AjaxSelect
from apps.emr.models import Route
from apps.masters.forms import TenantFormMixin
from apps.masters.models import Bed, Branch, Department, Medicine, Service
from apps.patients.models import Patient
from apps.staff.models import Doctor

from .models import (
    Admission,
    ConsentTemplate,
    DeathRecord,
    DietKind,
    DischargeSummary,
    DoseKind,
    FluidKind,
    NursingShift,
    Outcome,
)
from .services import free_beds


def _local_input(**attrs):
    return forms.DateTimeInput(attrs={"type": "datetime-local", **attrs}, format="%Y-%m-%dT%H:%M")


LOCAL_FORMATS = ["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"]


class BedChoiceField(forms.ModelChoiceField):
    """Beds grouped by ward, with the kind and the state, because a number alone says little."""

    def label_from_instance(self, bed):
        label = f"{bed.room.ward.name} / {bed.room.number} / {bed.number} -- {bed.bed_type.name}"
        return f"{label} ({bed.get_status_display()})" if bed.status != "vacant" else label


class WardFormMixin(TenantFormMixin):
    """Picks the signed-in doctor, and narrows doctors and beds to usable ones."""

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if "doctor" in self.fields:
            self.fields["doctor"].queryset = Doctor.objects.usable().select_related("user")
            me = getattr(user, "doctor", None) if user else None
            if me is not None and not self.is_bound:
                self.fields["doctor"].initial = me.pk


class AdmissionForm(WardFormMixin, forms.ModelForm):
    patient = forms.ModelChoiceField(
        queryset=None,
        label=_("Patient"),
        widget=AjaxSelect("/select2/patient/", _("Search by name, MRN or phone...")),
    )
    bed = BedChoiceField(queryset=None, label=_("Bed"))

    class Meta:
        model = Admission
        fields = [
            "patient",
            "branch",
            "bed",
            "consultant",
            "department",
            "source",
            "referred_by",
            "reason",
            "provisional_diagnosis",
            "expected_discharge_on",
            "guardian_name",
            "guardian_relation",
            "guardian_phone",
        ]
        widgets = {
            "reason": forms.Textarea(attrs={"rows": 3}),
            "expected_discharge_on": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, branch=None, **kwargs):
        super().__init__(*args, branch=branch, **kwargs)
        self.fields["patient"].queryset = Patient.objects.active()
        self.fields["branch"].queryset = Branch.objects.usable()
        self.fields["consultant"].queryset = Doctor.objects.usable().select_related("user")
        self.fields["department"].queryset = Department.objects.active()
        self.fields["department"].required = False
        # A bed picked on the board at another branch has to survive the trip here, so
        # validation accepts any bed and the service decides; only the list is short.
        self.fields["bed"].queryset = Bed.objects.active().select_related("room__ward", "bed_type")
        if branch is not None:
            self.fields["bed"].choices = [
                ("", "---------"),
                *[(bed.pk, self.fields["bed"].label_from_instance(bed)) for bed in free_beds(branch)],
            ]
            if not self.is_bound:
                self.fields["branch"].initial = branch.pk

    GROUPS = {
        "who": ("patient", "branch", "source", "referred_by"),
        "where": ("bed", "consultant", "department", "expected_discharge_on"),
        "why": ("reason", "provisional_diagnosis"),
        "guardian": ("guardian_name", "guardian_relation", "guardian_phone"),
    }

    @property
    def groups(self):
        titles = {
            "who": _("Who"),
            "where": _("Where, and under whom"),
            "why": _("Why"),
            "guardian": _("Guardian or attendant"),
        }
        return [(titles[key], [self[name] for name in names]) for key, names in self.GROUPS.items()]


class TransferForm(WardFormMixin, forms.Form):
    bed = BedChoiceField(queryset=None, label=_("New bed"))
    reason = forms.CharField(max_length=200, label=_("Why"))

    def __init__(self, *args, admission, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["bed"].queryset = free_beds(admission.branch)


class RoundForm(WardFormMixin, forms.Form):
    doctor = forms.ModelChoiceField(queryset=None, label=_("Doctor"))
    note = forms.CharField(label=_("Progress note"), widget=forms.Textarea(attrs={"rows": 3}))
    plan = forms.CharField(label=_("Plan"), required=False, widget=forms.Textarea(attrs={"rows": 2}))
    is_chargeable = forms.BooleanField(
        label=_("Charge the visit fee"),
        required=False,
        initial=True,
        help_text=_("One fee a day for each doctor, however many times they come."),
    )


class NursingNoteForm(WardFormMixin, forms.Form):
    note = forms.CharField(label=_("Note"), widget=forms.Textarea(attrs={"rows": 3}))
    shift = forms.ChoiceField(label=_("Shift"), choices=NursingShift.choices)
    is_handover = forms.BooleanField(label=_("For the next shift"), required=False)


class FluidForm(WardFormMixin, forms.Form):
    kind = forms.ChoiceField(
        label=_("What"),
        choices=[
            (_("In"), [c for c in FluidKind.choices if c[0] in ("oral", "iv", "blood", "tube")]),
            (_("Out"), [c for c in FluidKind.choices if c[0] not in ("oral", "iv", "blood", "tube")]),
        ],
    )
    millilitres = forms.IntegerField(label=_("ml"), min_value=1, max_value=5000)
    recorded_at = forms.DateTimeField(
        label=_("At"),
        required=False,
        widget=_local_input(),
        input_formats=LOCAL_FORMATS,
        help_text=_("Blank for now."),
    )
    note = forms.CharField(label=_("Note"), required=False, max_length=160)


class MedicineOrderForm(WardFormMixin, forms.Form):
    medicine = forms.ModelChoiceField(
        queryset=None,
        required=False,
        label=_("Medicine"),
        widget=AjaxSelect("/select2/medicine/", _("Search a medicine...")),
    )
    written_as = forms.CharField(
        label=_("Or in words"), required=False, max_length=200, help_text=_("When it is not on the list.")
    )
    dose = forms.CharField(label=_("Dose"), max_length=60)
    route = forms.ChoiceField(label=_("Route"), choices=Route.choices)
    kind = forms.ChoiceField(label=_("Given"), choices=DoseKind.choices)
    times = forms.CharField(
        label=_("Times"),
        required=False,
        help_text=_("08:00, 14:00, 22:00 -- or 1+0+1. Regular medicines only."),
    )
    max_per_day = forms.IntegerField(
        label=_("Most in 24 hours"),
        required=False,
        min_value=1,
        max_value=24,
        help_text=_("When-needed only."),
    )
    ends_on = forms.DateField(
        label=_("Last day"), required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    instructions = forms.CharField(label=_("Instructions"), required=False, max_length=200)
    doctor = forms.ModelChoiceField(queryset=None, label=_("Ordered by"))
    allergy_override = forms.CharField(
        label=_("If there is an allergy, why it is given anyway"), required=False, max_length=200
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["medicine"].queryset = Medicine.objects.active()


class DietForm(WardFormMixin, forms.Form):
    kind = forms.ChoiceField(label=_("Diet"), choices=DietKind.choices)
    instructions = forms.CharField(
        label=_("Instructions"),
        required=False,
        max_length=200,
        help_text=_("Allergies, no beef, small meals."),
    )


class ConsentForm(WardFormMixin, forms.Form):
    """The wording comes from a template when one is chosen, and can be changed either way."""

    template = forms.ModelChoiceField(
        queryset=None, required=False, label=_("Start from"), empty_label=_("Write it here")
    )
    title = forms.CharField(label=_("Consent for"), required=False, max_length=160)
    body = forms.CharField(label=_("Wording"), required=False, widget=forms.Textarea(attrs={"rows": 5}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["template"].queryset = ConsentTemplate.objects.active()

    def clean(self):
        data = super().clean()
        template = data.get("template")
        if template is not None:
            data["title"] = data.get("title") or template.name
            data["body"] = data.get("body") or template.body
        return data


class ChargeForm(WardFormMixin, forms.Form):
    service = forms.ModelChoiceField(
        queryset=None,
        label=_("Service"),
        widget=AjaxSelect("/select2/service/", _("Search the price list...")),
    )
    quantity = forms.IntegerField(label=_("How many"), min_value=1, max_value=999, initial=1)
    charged_on = forms.DateField(
        label=_("Date"), widget=forms.DateInput(attrs={"type": "date"}), initial=timezone.localdate
    )
    note = forms.CharField(label=_("Note"), required=False, max_length=100)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["service"].queryset = Service.objects.active()


class SummaryForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = DischargeSummary
        fields = [
            "final_diagnosis",
            "history",
            "investigations",
            "course",
            "procedures",
            "condition",
            "advice",
            "follow_up_on",
            "follow_up_note",
        ]
        widgets = {
            "final_diagnosis": forms.Textarea(attrs={"rows": 2}),
            "history": forms.Textarea(attrs={"rows": 4}),
            "investigations": forms.Textarea(attrs={"rows": 4}),
            "course": forms.Textarea(attrs={"rows": 6}),
            "procedures": forms.Textarea(attrs={"rows": 2}),
            "condition": forms.Textarea(attrs={"rows": 2}),
            "advice": forms.Textarea(attrs={"rows": 3}),
            "follow_up_on": forms.DateInput(attrs={"type": "date"}),
        }

    def clean_follow_up_on(self):
        day = self.cleaned_data["follow_up_on"]
        if day and day < timezone.localdate():
            raise forms.ValidationError(_("That date has passed."))
        return day


class DischargeForm(WardFormMixin, forms.Form):
    # Not "died": that comes from the death record, which orders the discharge itself.
    outcome = forms.ChoiceField(
        label=_("How the stay ended"), choices=[c for c in Outcome.choices if c[0] != Outcome.DIED]
    )
    note = forms.CharField(
        label=_("Note"),
        required=False,
        max_length=250,
        help_text=_("Needed when they leave against advice or have gone."),
    )


class DeathForm(WardFormMixin, forms.ModelForm):
    died_at = forms.DateTimeField(
        label=_("Date and time of death"), widget=_local_input(), input_formats=LOCAL_FORMATS
    )

    class Meta:
        model = DeathRecord
        fields = [
            "died_at",
            "immediate_cause",
            "antecedent_cause",
            "underlying_cause",
            "other_conditions",
            "certified_by",
        ]

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, user=user, **kwargs)
        self.fields["certified_by"].queryset = Doctor.objects.usable().select_related("user")
        me = getattr(user, "doctor", None) if user else None
        if me is not None and not self.is_bound:
            self.fields["certified_by"].initial = me.pk


class ReserveForm(WardFormMixin, forms.Form):
    held_for = forms.CharField(label=_("Held for"), max_length=160)
    hours = forms.IntegerField(label=_("Hours"), min_value=1, max_value=72, initial=6)
