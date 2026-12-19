"""Forms for the counter, the bill and the insurers."""

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.widgets import AjaxSelect
from apps.masters.forms import TenantFormMixin
from apps.masters.models import DiscountReason, Payer, PaymentKind, PaymentMode, Service, ServiceKind
from apps.patients.models import Patient
from apps.pharmacy.forms import lines_formset
from apps.staff.models import Doctor

from .models import LineKind, Package, PackageItem

DATE = {"widget": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}
MONEY = {"max_digits": 14, "decimal_places": 2}


def real_modes():
    """Ways of paying that bring money in. "On credit" is a promise."""
    return PaymentMode.objects.active().exclude(kind=PaymentKind.CREDIT)


class BillingForm(TenantFormMixin, forms.Form):
    """Every picker is filled when the form is made, with a hospital active."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        sources = {
            "mode": real_modes,
            "service": lambda: Service.objects.active(),
            "doctor": lambda: Doctor.objects.select_related("user"),
            "reason": lambda: DiscountReason.objects.active(),
            "payer": lambda: Payer.objects.active(),
            "patient": lambda: Patient.objects.all(),
        }
        for name, source in sources.items():
            if isinstance(self.fields.get(name), forms.ModelChoiceField):
                self.fields[name].queryset = source()


class FindPatientForm(BillingForm):
    patient = forms.ModelChoiceField(
        queryset=None,
        label=_("Patient"),
        widget=AjaxSelect("/select2/patient/", _("Find a patient by name, MRN or phone...")),
    )


# ----------------------------------------------------------------- on the bill


class ServiceForm(BillingForm):
    service = forms.ModelChoiceField(
        queryset=None,
        label=_("From the price list"),
        widget=AjaxSelect("/select2/service/", _("A service or a package...")),
    )
    quantity = forms.IntegerField(label=_("How many"), min_value=1, max_value=9999, initial=1)
    doctor = forms.ModelChoiceField(queryset=None, required=False, label=_("Done by"))
    note = forms.CharField(label=_("Note"), required=False, max_length=80)


class DiscountForm(BillingForm):
    reason = forms.ModelChoiceField(queryset=None, label=_("Why"))
    percent = forms.DecimalField(
        label=_("Percent"), required=False, min_value=0, max_value=100, max_digits=5, decimal_places=2
    )
    amount = forms.DecimalField(label=_("or an amount"), required=False, min_value=0, **MONEY)
    note = forms.CharField(label=_("Note"), required=False, max_length=200)


class PartForm(BillingForm):
    """One way of paying. The form set lets them split it over several."""

    mode = forms.ModelChoiceField(queryset=None, label=_("Paid by"))
    amount = forms.DecimalField(label=_("Amount"), min_value=0, **MONEY)
    reference = forms.CharField(label=_("Cheque or transaction number"), required=False, max_length=60)


def parts_formset(data=None, *, first=None, form_kwargs=None):
    """The payment lines, starting with one for `first` in cash."""
    cash = real_modes().filter(kind=PaymentKind.CASH).first()
    initial = [{"mode": cash, "amount": first or None}] if data is None else None
    made = lines_formset(PartForm, extra=0)
    return made(data, initial=initial, prefix="line", form_kwargs=form_kwargs)


class PayerNameForm(BillingForm):
    paid_by_name = forms.CharField(
        label=_("Paid by"), required=False, max_length=120, help_text=_("If it was not the patient.")
    )
    note = forms.CharField(label=_("Note"), required=False, max_length=200)


class RefundForm(BillingForm):
    amount = forms.DecimalField(label=_("Amount"), min_value=0, **MONEY)
    reason = forms.CharField(label=_("Why"), max_length=200)


class PayRefundForm(BillingForm):
    mode = forms.ModelChoiceField(queryset=None, label=_("Paid by"))
    reference = forms.CharField(label=_("Cheque or transaction number"), required=False, max_length=60)
    paid_to = forms.CharField(
        label=_("Given to"), required=False, max_length=120, help_text=_("If it was not the patient.")
    )


class WriteOffForm(BillingForm):
    amount = forms.DecimalField(label=_("Amount"), min_value=0, **MONEY)
    reason = forms.CharField(label=_("Why nobody will pay it"), max_length=200)


class DueNoteForm(BillingForm):
    note = forms.CharField(label=_("What they said"), max_length=250)
    promised_on = forms.DateField(label=_("Will pay on"), required=False, **DATE)


# ------------------------------------------------------------------- insurers


class ClaimForm(BillingForm):
    policy = forms.ModelChoiceField(queryset=None, label=_("Policy"))
    amount = forms.DecimalField(
        label=_("Their part"),
        required=False,
        min_value=0,
        help_text=_("Blank works it out from the policy."),
        **MONEY,
    )

    def __init__(self, *args, patient, has_bill=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["policy"].queryset = patient.policies.filter(payer__isnull=False).select_related("payer")
        if not has_bill:
            del self.fields["amount"]


class AmountForm(BillingForm):
    amount = forms.DecimalField(label=_("Their part"), min_value=0, **MONEY)


class PreauthForm(BillingForm):
    amount = forms.DecimalField(label=_("Ask them to agree to"), min_value=0, **MONEY)
    note = forms.CharField(label=_("Note"), required=False, max_length=250)


class AnswerForm(BillingForm):
    agreed = forms.DecimalField(
        label=_("They agreed to"), min_value=0, help_text=_("Nought if they refused."), **MONEY
    )
    reference = forms.CharField(label=_("Their approval number"), required=False, max_length=60)
    until = forms.DateField(label=_("Runs out on"), required=False, **DATE)
    note = forms.CharField(label=_("Note"), required=False, max_length=250)


class SubmitForm(BillingForm):
    reference = forms.CharField(label=_("Their claim number"), required=False, max_length=60)
    note = forms.CharField(label=_("Note"), required=False, max_length=250)


class NoteForm(BillingForm):
    note = forms.CharField(label=_("What they said"), max_length=250)


class ShortfallForm(BillingForm):
    to_patient = forms.DecimalField(label=_("The patient pays"), required=False, min_value=0, **MONEY)
    written_off = forms.DecimalField(label=_("Write off"), required=False, min_value=0, **MONEY)
    note = forms.CharField(label=_("Why they paid less"), max_length=200)


class SettlementForm(BillingForm):
    mode = forms.ModelChoiceField(queryset=None, label=_("How they paid"))
    reference = forms.CharField(label=_("Cheque or transaction number"), required=False, max_length=60)
    received_on = forms.DateField(label=_("Received on"), initial=timezone.localdate, **DATE)
    note = forms.CharField(label=_("Note"), required=False, max_length=200)


# -------------------------------------------------------------------- counters


class OpenShiftForm(BillingForm):
    opening_cash = forms.DecimalField(
        label=_("Cash in the drawer now"), min_value=0, initial=0, help_text=_("Count it."), **MONEY
    )
    counter = forms.CharField(label=_("Counter"), required=False, max_length=60)


class CashMoveForm(BillingForm):
    OUT, IN = "out", "in"
    way = forms.ChoiceField(label=_("Cash"), choices=[(OUT, _("Taken out")), (IN, _("Put in"))])
    amount = forms.DecimalField(label=_("Amount"), min_value=0, **MONEY)
    reason = forms.CharField(label=_("What for"), max_length=200)


class CloseShiftForm(BillingForm):
    counted = forms.DecimalField(label=_("Cash in the drawer now"), min_value=0, **MONEY)
    handed_to = forms.CharField(label=_("Handed to"), required=False, max_length=120)
    note = forms.CharField(
        label=_("Why it differs"),
        required=False,
        max_length=250,
        help_text=_("Only if it does not match what the drawer should hold."),
    )


class PayoutForm(BillingForm):
    mode = forms.ModelChoiceField(queryset=None, label=_("Paid by"))
    reference = forms.CharField(label=_("Cheque or transaction number"), required=False, max_length=60)
    paid_on = forms.DateField(label=_("Paid on"), initial=timezone.localdate, **DATE)


# -------------------------------------------------------------------- packages


class PackageForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = Package
        fields = ["service", "note", "is_active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        rows = Service.objects.active().filter(category__kind=ServiceKind.PACKAGE)
        taken = Package.objects.exclude(pk=self.instance.pk).values("service")
        self.fields["service"].queryset = rows.exclude(pk__in=taken)
        self.fields["service"].help_text = _("Its price on the price list is what the patient pays.")


class PackageItemForm(BillingForm):
    kind = forms.ChoiceField(label=_("Everything under"), required=False)
    service = forms.ModelChoiceField(
        queryset=None,
        required=False,
        label=_("or one service"),
        widget=AjaxSelect("/select2/service/", _("Search the price list...")),
    )
    max_quantity = forms.IntegerField(label=_("Up to how many"), required=False, min_value=1)
    max_amount = forms.DecimalField(label=_("Up to what amount"), required=False, min_value=0, **MONEY)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        kinds = [(key, label) for key, label in LineKind.choices if key != LineKind.PACKAGE]
        self.fields["kind"].choices = [("", "--"), *kinds]

    def clean(self):
        data = super().clean()
        if not self.has_changed() or data.get("DELETE"):
            return data
        if bool(data.get("kind")) == bool(data.get("service")):
            raise forms.ValidationError(_("Choose a kind of charge or one service, not both."))
        return data


def save_package(form, rows):
    """Replace what is in it. Bills already made kept their own figures."""
    package = form.save()
    package.items.all().delete()
    for row in rows:
        PackageItem.objects.create(tenant=package.tenant, package=package, **row)
    return package
