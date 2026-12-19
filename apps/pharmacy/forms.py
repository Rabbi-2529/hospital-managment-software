"""Forms for the counter, the shelves and the buying side."""

from decimal import Decimal

from django import forms
from django.forms import formset_factory
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.widgets import AjaxSelect
from apps.masters.forms import TenantFormMixin
from apps.masters.models import DiscountReason, Medicine, PaymentKind, PaymentMode
from apps.patients.models import Patient
from apps.subscriptions.features import app_included

from .models import (
    Batch,
    Customer,
    GoodsReceipt,
    MoveKind,
    Promotion,
    PurchaseOrderLine,
    ShelfRule,
    Store,
    Supplier,
    SupplierInvoice,
)

DATE = {"widget": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}


def _medicine_field(**kwargs):
    return forms.ModelChoiceField(
        queryset=None,
        label=_("Medicine"),
        widget=AjaxSelect("/select2/stocked_medicine/", _("Search or scan...")),
        **kwargs,
    )


class PharmacyForm(TenantFormMixin, forms.Form):
    """Every picker here is filled when the form is made, with a hospital active."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        sources = {
            "medicine": lambda: Medicine.objects.active(),
            "supplier": lambda: Supplier.objects.active(),
            "store": lambda: Store.objects.active(),
            "to_store": lambda: Store.objects.active(),
            "mode": lambda: PaymentMode.objects.active(),
            "discount_reason": lambda: DiscountReason.objects.active(),
            "patient": lambda: Patient.objects.active(),
        }
        for name, source in sources.items():
            if name in self.fields:
                self.fields[name].queryset = source()


# --------------------------------------------------------------------- counter


class CounterForm(PharmacyForm):
    patient = forms.ModelChoiceField(
        queryset=None,
        required=False,
        label=_("Patient"),
        widget=AjaxSelect("/select2/patient/", _("Search by name, MRN or phone...")),
    )
    on_bill = forms.BooleanField(
        required=False,
        label=_("Put it on their inpatient bill"),
        help_text=_("Only while they are admitted."),
    )
    customer_name = forms.CharField(required=False, max_length=120, label=_("Or a name"))
    customer_phone = forms.CharField(required=False, max_length=30, label=_("Phone"))
    prescribed_by = forms.CharField(
        required=False, max_length=160, label=_("Prescribed by"), help_text=_("Needed for a controlled drug.")
    )
    allergy_override = forms.CharField(
        required=False, max_length=200, label=_("If there is an allergy, what the doctor said")
    )
    discount = forms.DecimalField(
        required=False, min_value=0, max_digits=12, decimal_places=2, label=_("Discount")
    )
    discount_reason = forms.ModelChoiceField(queryset=None, required=False, label=_("Why the discount"))
    mode = forms.ModelChoiceField(queryset=None, required=False, label=_("Paid by"))
    reference = forms.CharField(required=False, max_length=60, label=_("Transaction number"))
    tendered = forms.DecimalField(
        required=False, min_value=0, max_digits=12, decimal_places=2, label=_("Cash given")
    )
    expected_total = forms.DecimalField(required=False, widget=forms.HiddenInput())

    #: Drawn beside the cart; the rest sit under the total.
    BUYER = (
        "patient",
        "on_bill",
        "customer_name",
        "customer_phone",
        "prescribed_by",
        "allergy_override",
    )
    PAYING = ("discount", "discount_reason", "mode", "reference", "tendered")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.tenant is not None and not app_included(self.tenant, "patients"):
            # A medicine shop has customers, not patients, and no wards to bill.
            del self.fields["patient"], self.fields["on_bill"]
            self.fields["customer_name"].label = _("Customer")

    @property
    def buyer_fields(self):
        return [self[name] for name in self.BUYER if name in self.fields]

    @property
    def paying_fields(self):
        return [self[name] for name in self.PAYING]


# --------------------------------------------------------------------- shelves


class ShelfRuleForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = ShelfRule
        fields = ["rack", "reorder_level", "reorder_quantity"]


class OpeningStockForm(PharmacyForm):
    medicine = _medicine_field()
    batch_no = forms.CharField(max_length=40, label=_("Batch"))
    expires_on = forms.DateField(label=_("Expires"), **DATE)
    units = forms.IntegerField(
        min_value=1, max_value=1000000, label=_("Units"), help_text=_("Single tablets, not boxes.")
    )
    unit_cost = forms.DecimalField(
        min_value=0, max_digits=12, decimal_places=4, required=False, label=_("Cost of one")
    )
    sale_price = forms.DecimalField(min_value=0, max_digits=10, decimal_places=2, label=_("Price of one"))


class BatchActionForm(PharmacyForm):
    """Counting, writing off and sending back, all from one row of the stock card."""

    ACTIONS = (
        ("count", _("Counted a different number")),
        (MoveKind.DAMAGED.value, _("Damaged: write off")),
        (MoveKind.EXPIRED.value, _("Expired: write off")),
        ("return", _("Send back to the supplier")),
    )
    batch = forms.ModelChoiceField(queryset=None, label=_("Batch"))
    action = forms.ChoiceField(choices=ACTIONS, label=_("What happened"))
    quantity = forms.IntegerField(
        min_value=0,
        max_value=1000000,
        label=_("Units"),
        help_text=_("For a count, how many are there. Otherwise, how many are going."),
    )
    note = forms.CharField(max_length=200, required=False, label=_("Why"))
    invoice = forms.ModelChoiceField(
        queryset=None, required=False, label=_("Credit comes off"), help_text=_("Returns only.")
    )
    credit = forms.DecimalField(
        min_value=0, max_digits=12, decimal_places=2, required=False, label=_("Credit")
    )

    def __init__(self, *args, store, medicine, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["batch"].queryset = Batch.objects.filter(
            medicine=medicine, levels__store=store, levels__quantity__gt=0
        )
        self.fields["batch"].label_from_instance = lambda b: f"{b.batch_no}, {b.expires_on:%b %Y}"
        self.fields["invoice"].queryset = SupplierInvoice.objects.filter(
            supplier__batches__medicine=medicine
        ).distinct()


# ------------------------------------------------------------------ transfers


class TransferForm(PharmacyForm):
    to_store = forms.ModelChoiceField(queryset=None, label=_("To"))
    note = forms.CharField(max_length=200, required=False, label=_("Note"))

    def __init__(self, *args, from_store=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["to_store"].queryset = Store.objects.active().exclude(pk=from_store.pk)


class TransferLineForm(PharmacyForm):
    medicine = _medicine_field()
    units = forms.IntegerField(min_value=1, max_value=1000000, label=_("Units"))


# --------------------------------------------------------------------- buying


class OrderForm(PharmacyForm):
    supplier = forms.ModelChoiceField(queryset=None, label=_("Supplier"))
    expected_on = forms.DateField(required=False, label=_("Expected"), **DATE)
    note = forms.CharField(max_length=250, required=False, label=_("Note to the supplier"))


class OrderLineForm(PharmacyForm):
    medicine = _medicine_field()
    packs = forms.IntegerField(min_value=1, max_value=100000, label=_("Packs"))
    pack_size = forms.IntegerField(min_value=1, max_value=100000, label=_("Units in a pack"))
    pack_cost = forms.DecimalField(min_value=0, max_digits=12, decimal_places=2, label=_("Cost of a pack"))


class ReceiptForm(PharmacyForm):
    supplier = forms.ModelChoiceField(queryset=None, label=_("Supplier"))
    challan_no = forms.CharField(max_length=40, required=False, label=_("Delivery note number"))
    note = forms.CharField(max_length=200, required=False, label=_("Note"))


class ReceiptLineForm(PharmacyForm):
    medicine = _medicine_field()
    order_line = forms.ModelChoiceField(queryset=None, required=False, widget=forms.HiddenInput())
    batch_no = forms.CharField(max_length=40, label=_("Batch"))
    expires_on = forms.DateField(label=_("Expires"), **DATE)
    packs = forms.IntegerField(min_value=1, max_value=100000, label=_("Packs"))
    free_packs = forms.IntegerField(min_value=0, max_value=100000, required=False, label=_("Free"))
    pack_size = forms.IntegerField(min_value=1, max_value=100000, label=_("In a pack"))
    pack_cost = forms.DecimalField(min_value=0, max_digits=12, decimal_places=2, label=_("Pack cost"))
    sale_price = forms.DecimalField(min_value=0, max_digits=10, decimal_places=2, label=_("Price of one"))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["order_line"].queryset = PurchaseOrderLine.objects.all()


class InvoiceForm(PharmacyForm):
    supplier = forms.ModelChoiceField(queryset=None, label=_("Supplier"))
    invoice_no = forms.CharField(max_length=40, label=_("Their invoice number"))
    invoice_date = forms.DateField(label=_("Invoice date"), initial=timezone.localdate, **DATE)
    due_on = forms.DateField(
        required=False, label=_("Pay by"), help_text=_("Left blank, the supplier's usual days."), **DATE
    )
    amount = forms.DecimalField(min_value=0, max_digits=14, decimal_places=2, label=_("Amount"))
    receipts = forms.ModelMultipleChoiceField(queryset=None, required=False, label=_("Deliveries it covers"))
    note = forms.CharField(max_length=200, required=False, label=_("Note"))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["receipts"].queryset = GoodsReceipt.objects.filter(invoice__isnull=True).select_related(
            "supplier"
        )
        self.fields["receipts"].label_from_instance = lambda r: f"{r.number}, {r.supplier}, {r.total}"


class PaymentForm(PharmacyForm):
    amount = forms.DecimalField(min_value=0, max_digits=14, decimal_places=2, label=_("Amount"))
    mode = forms.ModelChoiceField(queryset=None, label=_("Paid by"))
    reference = forms.CharField(max_length=60, required=False, label=_("Cheque or transaction number"))
    paid_on = forms.DateField(label=_("Paid on"), initial=timezone.localdate, **DATE)


def lines_formset(form_class, *, extra):
    return formset_factory(form_class, extra=extra, can_delete=True, max_num=200)


def line_data(formset, key="medicine"):
    """The rows somebody filled in and did not take off again."""
    rows = []
    for form in formset.forms:
        data = getattr(form, "cleaned_data", None)
        if data and data.get(key) and not data.get("DELETE"):
            rows.append({name: value for name, value in data.items() if name != "DELETE"})
    return rows


# ------------------------------------------------------- customers and offers (M3)


class AjaxSelectMultiple(AjaxSelect):
    """Several chosen, each searched for on the server."""

    allow_multiple_selected = True

    def value_from_datadict(self, data, files, name):
        return data.getlist(name) if hasattr(data, "getlist") else data.get(name)

    def value_omitted_from_data(self, data, files, name):
        return False


class CustomerForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = Customer
        fields = [
            "name",
            "phone",
            "address",
            "patient",
            "credit_limit",
            "discount_percent",
            "opening_due",
            "note",
            "is_active",
        ]
        widgets = {"patient": AjaxSelect("/select2/patient/", _("Search by name, phone or MRN..."))}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.tenant is not None and not app_included(self.tenant, "patients"):
            del self.fields["patient"]

    def clean_phone(self):
        phone = (self.cleaned_data.get("phone") or "").strip()
        if phone and Customer.objects.filter(phone=phone).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(_("Another customer has that phone number."))
        return phone


class CollectForm(PharmacyForm):
    amount = forms.DecimalField(min_value=Decimal("0.01"), max_digits=12, decimal_places=2, label=_("Amount"))
    mode = forms.ModelChoiceField(queryset=None, label=_("Paid by"))
    reference = forms.CharField(max_length=60, required=False, label=_("Transaction number"))
    note = forms.CharField(max_length=200, required=False, label=_("Note"))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["mode"].queryset = PaymentMode.objects.active().exclude(kind=PaymentKind.CREDIT)


class PromotionForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = Promotion
        fields = ["name", "percent", "starts_on", "ends_on", "medicines", "category", "is_active"]
        widgets = {
            "starts_on": DATE["widget"],
            "ends_on": DATE["widget"],
            "medicines": AjaxSelectMultiple("/select2/medicine/", _("Search for medicines...")),
        }

    def clean(self):
        data = super().clean()
        starts, ends = data.get("starts_on"), data.get("ends_on")
        if starts and ends and ends < starts:
            self.add_error("ends_on", _("It cannot end before it starts."))
        if data.get("medicines") and data.get("category"):
            self.add_error("category", _("Choose medicines or a category, not both."))
        return data


class StoreSettingsForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = Store
        fields = ["vat_percent", "round_to", "points_per_100", "point_value"]


# ------------------------------------------------------------- shelf work (M4)


class CountStartForm(PharmacyForm):
    rack = forms.CharField(
        max_length=30, required=False, label=_("Rack"), help_text=_("Empty: the whole store.")
    )
    note = forms.CharField(max_length=200, required=False, label=_("Note"))


class RequestForm(PharmacyForm):
    asked_of = forms.ModelChoiceField(queryset=None, label=_("Ask"))
    note = forms.CharField(max_length=200, required=False, label=_("Note"))

    def __init__(self, *args, wanted_at=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["asked_of"].queryset = Store.objects.active().exclude(pk=wanted_at.pk)


class RequestLineForm(PharmacyForm):
    medicine = forms.ModelChoiceField(
        queryset=None, label=_("Medicine"), widget=AjaxSelect("/select2/medicine/", _("Search or scan..."))
    )
    units = forms.IntegerField(min_value=1, max_value=1000000, label=_("Units"))
