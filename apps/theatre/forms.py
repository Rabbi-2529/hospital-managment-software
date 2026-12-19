"""Forms for asking for an operation, booking it, and writing it up."""

from django import forms
from django.contrib.auth import get_user_model
from django.utils.translation import gettext_lazy as _

from apps.core.widgets import AjaxSelect
from apps.ipd.forms import LOCAL_FORMATS, WardFormMixin, _local_input
from apps.ipd.models import ConsentForm as Consent
from apps.masters.forms import TenantFormMixin
from apps.masters.models import Medicine
from apps.patients.models import Patient
from apps.pharmacy.models import Store
from apps.staff.models import Doctor

from .models import OperationNote, Procedure, Surgery, TeamRole, Theatre


class RequestForm(WardFormMixin, forms.ModelForm):
    patient = forms.ModelChoiceField(
        queryset=None,
        label=_("Patient"),
        widget=AjaxSelect("/select2/patient/", _("Search by name, MRN or phone...")),
    )

    class Meta:
        model = Surgery
        fields = [
            "patient",
            "procedure",
            "side",
            "diagnosis",
            "surgeon",
            "urgency",
            "anaesthesia",
            "asa_grade",
            "needs",
        ]

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, user=user, **kwargs)
        self.fields["patient"].queryset = Patient.objects.active()
        self.fields["procedure"].queryset = Procedure.objects.active()
        self.fields["surgeon"].queryset = Doctor.objects.usable().select_related("user")
        me = getattr(user, "doctor", None) if user else None
        if me is not None and not self.is_bound:
            self.fields["surgeon"].initial = me.pk


class BookingForm(TenantFormMixin, forms.Form):
    theatre = forms.ModelChoiceField(queryset=None, label=_("Theatre"))
    starts_at = forms.DateTimeField(label=_("Starts"), widget=_local_input(), input_formats=LOCAL_FORMATS)
    minutes = forms.IntegerField(label=_("Minutes"), min_value=5, max_value=1440)

    def __init__(self, *args, surgery, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["theatre"].queryset = Theatre.objects.active().filter(branch=surgery.branch)
        people = (
            get_user_model()
            .objects.filter(tenant=surgery.tenant, is_active=True)
            .exclude(pk=surgery.surgeon.user_id)
            .order_by("full_name")
        )
        for role, label in TeamRole.choices:
            # An assistant and an anaesthetist are doctors. The rest can be anybody on the staff.
            medical = role in (TeamRole.ASSISTANT, TeamRole.ANAESTHETIST)
            field = forms.ModelMultipleChoiceField(
                queryset=people.filter(doctor__isnull=False) if medical else people,
                required=False,
                label=label,
            )
            field.widget.attrs["class"] = "select2 form-select"
            field.label_from_instance = lambda person: person.full_name
            self.fields[role] = field

    def team(self):
        return [(person, role) for role in TeamRole.values for person in self.cleaned_data.get(role) or []]


class ConsentPickForm(TenantFormMixin, forms.Form):
    consent = forms.ModelChoiceField(queryset=None, required=False, label=_("Signed consent"))
    waiver = forms.CharField(
        required=False,
        max_length=250,
        label=_("Or why there is none"),
        help_text=_("Emergencies only: who could not sign, and which doctor decided."),
    )

    def __init__(self, *args, surgery, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["consent"].queryset = Consent.objects.filter(
            admission__patient=surgery.patient, signed_at__isnull=False, is_refused=False
        )


class ItemForm(TenantFormMixin, forms.Form):
    store = forms.ModelChoiceField(queryset=None, label=_("From"))
    medicine = forms.ModelChoiceField(
        queryset=None,
        label=_("Item"),
        widget=AjaxSelect("/select2/theatre_item/", _("Search or scan...")),
    )
    quantity = forms.IntegerField(min_value=1, max_value=10000, initial=1, label=_("Units"))
    is_implant = forms.BooleanField(
        required=False, label=_("It stays in the patient"), help_text=_("A plate, a lens, a mesh.")
    )
    serial_no = forms.CharField(
        required=False, max_length=80, label=_("Serial or lot number"), help_text=_("Implants only.")
    )

    def __init__(self, *args, branch=None, **kwargs):
        super().__init__(*args, **kwargs)
        stores = Store.objects.active().filter(branch=branch)
        self.fields["store"].queryset = stores
        self.fields["medicine"].queryset = Medicine.objects.active()
        if not self.is_bound:
            own = stores.filter(sells=False).first() or stores.first()
            self.fields["store"].initial = own.pk if own else None


class NoteForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = OperationNote
        fields = [
            "diagnosis_after",
            "done",
            "findings",
            "technique",
            "anaesthetic",
            "blood_loss_ml",
            "specimens",
            "complications",
            "orders",
        ]
        widgets = {
            name: forms.Textarea(attrs={"rows": rows})
            for name, rows in (
                ("done", 3),
                ("findings", 3),
                ("technique", 5),
                ("anaesthetic", 3),
                ("orders", 4),
            )
        }
