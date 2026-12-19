"""Patient forms.

Two things here are not boilerplate:

* **Age without a date of birth.** The form takes either, because many people do not
  know their date of birth. Give an age and the model stores a date derived from it,
  flagged as estimated -- see the note at the top of `models.py`.
* **The webcam photo** arrives as a base64 data URL in a hidden field, because a
  `<canvas>` has nothing to put in a file input. It is decoded here, size-checked and
  turned into a real upload, so the model never learns where the picture came from.
"""

import base64
import binascii
import uuid

from django import forms
from django.core.files.base import ContentFile
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.masters.forms import NoDuplicatesMixin, style
from apps.masters.models import Branch, Diagnosis, Payer

from .models import (
    ChronicCondition,
    NextOfKin,
    Patient,
    PatientAllergy,
    PatientDocument,
    PatientInsurance,
)

MAX_PHOTO_BYTES = 3 * 1024 * 1024


class TenantFormMixin(NoDuplicatesMixin):
    """Scopes relation fields and stamps the tenant, as the master forms do."""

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

    def save(self, commit=True):
        obj = super().save(commit=False)
        if getattr(obj, "tenant_id", None) is None and self.tenant is not None:
            obj.tenant = self.tenant
        if commit:
            obj.save()
            self.save_m2m()
        return obj


class PatientForm(TenantFormMixin, forms.ModelForm):
    age_years = forms.IntegerField(
        label=_("Age (years)"),
        required=False,
        min_value=0,
        max_value=130,
        help_text=_("Fill this in only when the date of birth is not known."),
    )
    age_months = forms.IntegerField(label=_("and months"), required=False, min_value=0, max_value=11)
    photo_data = forms.CharField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = Patient
        fields = [
            "full_name",
            "gender",
            "date_of_birth",
            "blood_group",
            "marital_status",
            "phone",
            "alt_phone",
            "email",
            "address",
            "city",
            "district",
            "postcode",
            "country",
            "nid",
            "passport_no",
            "birth_certificate_no",
            "guardian_name",
            "occupation",
            "religion",
            "branch",
            "photo",
            "notes",
        ]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 2}),
            "notes": forms.Textarea(attrs={"rows": 3}),
            "date_of_birth": forms.DateInput(attrs={"type": "date"}),
        }

    #: How the fields are laid out on the page. Named here rather than matched in the
    #: template: `{% if field.name in "a,b,c" %}` is substring matching, so "name"
    #: silently matches "full_name" and a field lands in two panels at once.
    GROUPS = {
        "person": [
            "full_name",
            "gender",
            "date_of_birth",
            "age_years",
            "age_months",
            "blood_group",
            "marital_status",
            "guardian_name",
            "occupation",
            "religion",
        ],
        "contact": ["phone", "alt_phone", "email", "address", "city", "district", "postcode", "country"],
        "identity": ["nid", "passport_no", "birth_certificate_no", "branch", "notes"],
    }

    @property
    def person_fields(self):
        return self._group("person")

    @property
    def contact_fields(self):
        return self._group("contact")

    @property
    def identity_fields(self):
        return self._group("identity")

    def _group(self, key):
        return [self[name] for name in self.GROUPS[key] if name in self.fields]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["branch"].queryset = Branch.objects.filter(tenant=self.tenant).usable()
        if self.branch is not None and not self.instance.pk:
            self.fields["branch"].initial = self.branch
        instance = self.instance
        if instance.pk and instance.date_of_birth and instance.dob_is_estimated:
            # Show the age back, not a date nobody gave us.
            self.fields["age_years"].initial = instance.age_years
            self.fields["date_of_birth"].initial = None

    def clean(self):
        data = super().clean()
        dob = data.get("date_of_birth")
        years, months = data.get("age_years"), data.get("age_months")

        if dob and dob > timezone.localdate():
            self.add_error("date_of_birth", _("That is in the future."))
        if not dob and years is None and months is None:
            self.add_error("date_of_birth", _("Give a date of birth, or an age if it is not known."))
        if dob and (years is not None or months is not None):
            self.add_error("age_years", _("Give a date of birth or an age, not both."))
        return data

    def clean_photo_data(self):
        """Turn a canvas data URL into an uploaded file."""
        raw = (self.cleaned_data.get("photo_data") or "").strip()
        if not raw:
            return None
        if "," in raw:
            header, raw = raw.split(",", 1)
            if "image/" not in header:
                raise forms.ValidationError(_("That capture is not an image."))
        try:
            binary = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise forms.ValidationError(_("That capture could not be read. Take it again.")) from exc
        if len(binary) > MAX_PHOTO_BYTES:
            raise forms.ValidationError(_("That photo is too large."))
        return ContentFile(binary, name=f"capture-{uuid.uuid4().hex[:10]}.jpg")

    def save(self, commit=True):
        patient = super().save(commit=False)
        years, months = self.cleaned_data.get("age_years"), self.cleaned_data.get("age_months")
        if not self.cleaned_data.get("date_of_birth") and (years is not None or months is not None):
            patient.date_of_birth = Patient.dob_from_age(years or 0, months or 0)
            patient.dob_is_estimated = True
        elif self.cleaned_data.get("date_of_birth"):
            patient.dob_is_estimated = False

        # The form asks for everything a provisional record was missing.
        patient.is_provisional = False

        captured = self.cleaned_data.get("photo_data")
        if captured is not None:
            patient.photo = captured

        if patient.registered_by_id is None and self.actor is not None:
            patient.registered_by = self.actor
        if getattr(patient, "tenant_id", None) is None and self.tenant is not None:
            patient.tenant = self.tenant
        if commit:
            patient.save()
        return patient


class PatientSearchForm(forms.Form):
    """The duplicate check a receptionist runs before registering anyone."""

    q = forms.CharField(
        label=_("Name, MRN, phone or national ID"),
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "autofocus": True}),
    )


class NextOfKinForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = NextOfKin
        fields = ["name", "relationship", "phone", "address", "is_emergency_contact"]
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}


class AllergyForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = PatientAllergy
        fields = ["substance", "kind", "severity", "reaction", "noted_on"]
        widgets = {"noted_on": forms.DateInput(attrs={"type": "date"})}


class ConditionForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = ChronicCondition
        fields = ["name", "diagnosis", "since", "notes", "is_active"]
        widgets = {"since": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # ICD-10 is global and tens of thousands of rows long, so this one is a
        # remote picker rather than a dropdown holding every code there is.
        self.fields["diagnosis"].queryset = Diagnosis.objects.active()
        self.fields["diagnosis"].widget.attrs.update(
            {
                "class": "form-select select2",
                "data-ajax-url": reverse("core:select2", kwargs={"key": "diagnosis"}),
                "data-min-length": 2,
                "data-placeholder": _("Search ICD-10..."),
            }
        )


class InsuranceForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = PatientInsurance
        fields = [
            "payer",
            "provider",
            "policy_no",
            "holder_name",
            "valid_from",
            "valid_to",
            "coverage_limit",
            "copay_percent",
            "is_primary",
            "note",
        ]
        widgets = {
            "valid_from": forms.DateInput(attrs={"type": "date"}),
            "valid_to": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["payer"].queryset = Payer.objects.active()
        self.fields["provider"].required = False
        self.fields["provider"].help_text = _("As printed on the card. Blank uses the name above.")

    def clean(self):
        data = super().clean()
        if not data.get("provider"):
            if data.get("payer"):
                data["provider"] = data["payer"].name
            else:
                self.add_error("provider", _("Say who it is with."))
        start, end = data.get("valid_from"), data.get("valid_to")
        if start and end and end < start:
            self.add_error("valid_to", _("That is before the policy starts."))
        return data


class DocumentForm(TenantFormMixin, forms.ModelForm):
    MAX_BYTES = 20 * 1024 * 1024

    class Meta:
        model = PatientDocument
        fields = ["title", "kind", "file", "document_date", "note"]
        widgets = {"document_date": forms.DateInput(attrs={"type": "date"})}

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > self.MAX_BYTES:
            raise forms.ValidationError(_("That file is larger than 20 MB."))
        return upload


class MergeForm(forms.Form):
    """Confirming a merge. The reason is required because this cannot be undone."""

    reason = forms.CharField(
        label=_("Why are these the same person?"),
        max_length=250,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("e.g. registered twice on 3 June")}
        ),
    )
    confirm = forms.BooleanField(
        label=_("I have checked both records and they are the same person"),
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
