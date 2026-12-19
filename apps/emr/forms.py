"""Forms for the consultation screen.

The clinical note is one long form rather than a wizard. A doctor with a patient in
front of them is not going to click Next four times, and a wizard would make it
impossible to jump back to the complaint while writing the examination.
"""

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.core.widgets import search_on_server
from apps.masters.forms import TenantFormMixin, style
from apps.masters.models import Department, Medicine
from apps.staff.models import Doctor

from .models import (
    COMMON_FREQUENCIES,
    Certificate,
    CertificateKind,
    Consultation,
    ConsultationAttachment,
    PrescriptionTemplate,
    Route,
    Vitals,
)


class ConsultationForm(TenantFormMixin, forms.ModelForm):
    """The note. Grouped so the template does not have to guess what goes where."""

    class Meta:
        model = Consultation
        fields = [
            "chief_complaint",
            "history_present",
            "past_history",
            "family_history",
            "personal_history",
            "examination",
            "clinical_note",
            "advice",
            "referral_to",
            "referral_note",
            "follow_up_on",
            "follow_up_note",
        ]
        widgets = {
            "chief_complaint": forms.Textarea(attrs={"rows": 2}),
            "history_present": forms.Textarea(attrs={"rows": 4}),
            "past_history": forms.Textarea(attrs={"rows": 2}),
            "family_history": forms.Textarea(attrs={"rows": 2}),
            "personal_history": forms.Textarea(attrs={"rows": 2}),
            "examination": forms.Textarea(attrs={"rows": 5}),
            "clinical_note": forms.Textarea(attrs={"rows": 3}),
            "advice": forms.Textarea(attrs={"rows": 3}),
            "referral_note": forms.Textarea(attrs={"rows": 2}),
            "follow_up_on": forms.DateInput(attrs={"type": "date"}),
        }

    GROUPS = {
        "complaint": ["chief_complaint", "history_present"],
        "history": ["past_history", "family_history", "personal_history"],
        "examination": ["examination", "clinical_note"],
        "plan": ["advice", "follow_up_on", "follow_up_note", "referral_to", "referral_note"],
    }

    def _group(self, key):
        return [self[name] for name in self.GROUPS[key]]

    @property
    def complaint_fields(self):
        return self._group("complaint")

    @property
    def history_fields(self):
        return self._group("history")

    @property
    def examination_fields(self):
        return self._group("examination")

    @property
    def plan_fields(self):
        return self._group("plan")


class VitalsForm(TenantFormMixin, forms.ModelForm):
    """Every field optional. A nurse who only had time for a pulse records a pulse."""

    class Meta:
        model = Vitals
        fields = [
            "systolic",
            "diastolic",
            "pulse",
            "temperature",
            "respiratory_rate",
            "spo2",
            "weight_kg",
            "height_cm",
            "blood_sugar",
            "blood_sugar_timing",
            "note",
        ]
        widgets = {
            "blood_sugar_timing": forms.Select(
                choices=[
                    ("", "---------"),
                    ("fasting", _("Fasting")),
                    ("random", _("Random")),
                    ("2h_after", _("Two hours after food")),
                ]
            ),
        }

    def clean(self):
        data = super().clean()
        if not any(
            data.get(field) is not None and data.get(field) != ""
            for field in self.Meta.fields
            if field not in ("note", "blood_sugar_timing")
        ):
            raise forms.ValidationError(_("Record at least one reading."))
        return data


class PrescriptionLineForm(forms.Form):
    """One line of the builder. Rendered as a formset the page can clone."""

    medicine = forms.ModelChoiceField(queryset=Medicine.objects.none(), required=False, label=_("Medicine"))
    written_as = forms.CharField(
        max_length=200,
        required=False,
        label=_("Or write it"),
        help_text=_("For something not on the list."),
    )
    dose = forms.CharField(max_length=60, required=False, label=_("Dose"))
    frequency = forms.CharField(
        max_length=40,
        required=False,
        label=_("Frequency"),
        widget=forms.Select(choices=[("", "---------"), *COMMON_FREQUENCIES]),
    )
    duration = forms.CharField(max_length=40, required=False, label=_("Duration"))
    route = forms.ChoiceField(choices=Route.choices, required=False, initial=Route.ORAL, label=_("Route"))
    instructions = forms.CharField(max_length=200, required=False, label=_("Instructions"))

    def __init__(self, *args, tenant=None, **kwargs):
        super().__init__(*args, **kwargs)
        if tenant is not None:
            with tenant_context(tenant):
                self.fields["medicine"].queryset = Medicine.objects.prescribable()
        self.fields["medicine"].widget.attrs.update({"class": "select2", "data-ajax-url": ""})
        style(self)

    def clean(self):
        data = super().clean()
        if not data.get("medicine") and not (data.get("written_as") or "").strip():
            # Not an error: an empty line is how a doctor removes one.
            return data
        return data


PrescriptionFormSet = forms.formset_factory(PrescriptionLineForm, extra=0, can_delete=True)


class CertificateForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = Certificate
        fields = ["kind", "issued_on", "from_date", "to_date", "diagnosis_text", "body"]
        widgets = {
            "issued_on": forms.DateInput(attrs={"type": "date"}),
            "from_date": forms.DateInput(attrs={"type": "date"}),
            "to_date": forms.DateInput(attrs={"type": "date"}),
            "body": forms.Textarea(attrs={"rows": 5}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Left blank, `issue_certificate` writes the usual wording for the kind.
        self.fields["body"].required = False
        self.fields["body"].help_text = _("Leave blank for the usual wording.")

    def clean(self):
        data = super().clean()
        if data.get("kind") == CertificateKind.SICK_LEAVE and not data.get("from_date"):
            raise forms.ValidationError({"from_date": _("A sick-leave certificate has to say from when.")})
        return data


class AttachmentForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = ConsultationAttachment
        fields = ["title", "file", "note"]


class TemplateForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = PrescriptionTemplate
        fields = ["name", "note", "is_shared", "is_active"]


class StartConsultationForm(TenantFormMixin, forms.Form):
    """Opening a note for a walk-in, with no appointment behind it."""

    patient = forms.ModelChoiceField(queryset=None, label=_("Patient"))
    doctor = forms.ModelChoiceField(queryset=None, label=_("Doctor"))
    department = forms.ModelChoiceField(queryset=None, required=False, label=_("Department"))
    kind = forms.ChoiceField(
        choices=[("opd", _("Outpatient")), ("emergency", _("Emergency")), ("tele", _("Teleconsultation"))],
        initial="opd",
        label=_("Kind of visit"),
    )

    def __init__(self, *args, **kwargs):
        from apps.patients.models import Patient

        tenant = kwargs.get("tenant")
        super().__init__(*args, **kwargs)
        with tenant_context(tenant) if tenant else _nullcontext():
            self.fields["patient"].queryset = Patient.objects.active()
            self.fields["doctor"].queryset = Doctor.objects.alive().select_related("user")
            self.fields["department"].queryset = Department.objects.active()
        search_on_server(self.fields["patient"], "/select2/patient/", _("Search by name, MRN or phone..."))
        style(self)


class _nullcontext:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False
