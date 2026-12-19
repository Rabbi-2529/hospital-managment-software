"""Forms for the storeroom and the asset register."""

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.widgets import AjaxSelect
from apps.masters.forms import TenantFormMixin
from apps.masters.models import Department
from apps.pharmacy.models import Supplier

from .assets import check_asset
from .models import (
    Asset,
    AssetCategory,
    Item,
    ItemCategory,
    ItemLevel,
    ItemMoveKind,
    JobKind,
    ServiceContract,
    Storeroom,
)
from .stock import BY_HAND

DATE = {"widget": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}


def _item_field():
    return forms.ModelChoiceField(
        queryset=None,
        label=_("Item"),
        widget=AjaxSelect("/select2/store_item/", _("Search or scan..."), min_length=1),
    )


def _departments(branch):
    rows = Department.objects.filter(is_active=True).select_related("branch")
    return rows.filter(branch=branch) if branch else rows


class StoreForm(TenantFormMixin, forms.Form):
    """Every picker is filled when the form is made, with a hospital active."""

    def __init__(self, *args, store=None, **kwargs):
        super().__init__(*args, **kwargs)
        sources = {
            "item": lambda: Item.objects.active(),
            "supplier": lambda: Supplier.objects.active(),
            "category": lambda: ItemCategory.objects.active(),
            "department": lambda: _departments(store.branch if store else self.branch),
            "to_store": lambda: Storeroom.objects.active().exclude(pk=store.pk if store else None),
        }
        for name, source in sources.items():
            if name in self.fields:
                self.fields[name].queryset = source()


# ------------------------------------------------------------------------ stock


class OpeningForm(StoreForm):
    item = _item_field()
    units = forms.IntegerField(min_value=1, max_value=1000000, label=_("How many"))
    unit_cost = forms.DecimalField(
        min_value=0, max_digits=12, decimal_places=4, required=False, label=_("Cost of one")
    )


class RuleForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = ItemLevel
        fields = ["min_level", "location"]


class CorrectForm(StoreForm):
    kind = forms.ChoiceField(
        choices=[(kind, label) for kind, label in ItemMoveKind.choices if kind in BY_HAND],
        label=_("What happened"),
    )
    units = forms.IntegerField(min_value=1, max_value=1000000, label=_("How many"))
    department = forms.ModelChoiceField(
        queryset=None, required=False, label=_("Department"), help_text=_("If they handed it back.")
    )
    note = forms.CharField(max_length=200, label=_("Note"))


class TransferForm(StoreForm):
    to_store = forms.ModelChoiceField(queryset=None, label=_("To"))
    units = forms.IntegerField(min_value=1, max_value=1000000, label=_("How many"))
    note = forms.CharField(max_length=200, required=False, label=_("Note"))


class ReceiptForm(StoreForm):
    supplier = forms.ModelChoiceField(
        queryset=None,
        required=False,
        label=_("Supplier"),
        help_text=_("Blank for a gift or a cash purchase."),
    )
    challan_no = forms.CharField(max_length=40, required=False, label=_("Delivery note or invoice number"))
    note = forms.CharField(max_length=200, required=False, label=_("Note"))


class ReceiptLineForm(StoreForm):
    item = _item_field()
    quantity = forms.IntegerField(min_value=1, max_value=1000000, label=_("How many"))
    amount = forms.DecimalField(min_value=0, max_digits=12, decimal_places=2, label=_("Cost of the line"))


class RequisitionForm(StoreForm):
    department = forms.ModelChoiceField(queryset=None, label=_("For"))
    needed_by = forms.DateField(required=False, label=_("Needed by"), **DATE)
    reason = forms.CharField(max_length=200, required=False, label=_("What it is for"))


class RequisitionLineForm(StoreForm):
    item = _item_field()
    quantity = forms.IntegerField(min_value=1, max_value=100000, label=_("How many"))


class CountForm(StoreForm):
    category = forms.ModelChoiceField(
        queryset=None, required=False, label=_("Only"), help_text=_("Blank counts the whole store.")
    )
    note = forms.CharField(max_length=200, required=False, label=_("Note"))


# ----------------------------------------------------------------------- assets


class AssetForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = Asset
        fields = [
            "category",
            "name",
            "make",
            "serial_no",
            "branch",
            "department",
            "place",
            "supplier",
            "invoice_no",
            "bought_on",
            "cost",
            "salvage",
            "method",
            "life_years",
            "rate",
            "warranty_until",
            "service_due_on",
            "note",
        ]
        widgets = {
            name: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
            for name in ("bought_on", "warranty_until", "service_due_on")
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = AssetCategory.objects.active()
        self.fields["department"].queryset = _departments(None)
        self.fields["department"].label_from_instance = lambda row: f"{row.name} ({row.branch})"
        if self.instance.pk:
            # Where it is changes by moving it, which leaves a trail.
            for name in ("branch", "department", "place"):
                del self.fields[name]

    def clean(self):
        data = super().clean()
        bought = data.get("bought_on")
        if bought and bought > timezone.localdate():
            self.add_error("bought_on", _("That date has not come yet."))
        warranty = data.get("warranty_until")
        if warranty and bought and warranty < bought:
            self.add_error("warranty_until", _("The warranty ends before it was bought."))
        return data

    def _post_clean(self):
        super()._post_clean()
        if not self.errors:
            try:
                check_asset(self.instance)
            except ValidationError as exc:
                self.add_error(None, exc)


class AssetMoveForm(StoreForm):
    department = forms.ModelChoiceField(queryset=None, required=False, label=_("Department"))
    place = forms.CharField(max_length=80, required=False, label=_("Where in it"))
    note = forms.CharField(max_length=200, required=False, label=_("Note"))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["department"].queryset = _departments(None)
        self.fields["department"].label_from_instance = lambda row: f"{row.name} ({row.branch})"


class JobForm(StoreForm):
    kind = forms.ChoiceField(choices=JobKind.choices, label=_("What"))
    problem = forms.CharField(max_length=250, label=_("What is wrong, or what is due"))
    stops_use = forms.BooleanField(required=False, label=_("It cannot be used until this is done"))


class FaultForm(JobForm):
    """The same report, from somebody who is not on the asset's own page and may not open it."""

    asset = forms.ModelChoiceField(queryset=None, label=_("Which one"))
    field_order = ["asset", "kind", "problem", "stops_use"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        held = Asset.objects.held().select_related("department").order_by("name", "number")
        if self.branch is not None:
            held = held.filter(branch=self.branch)
        self.fields["asset"].queryset = held
        self.fields["asset"].label_from_instance = lambda row: ", ".join(
            str(part) for part in (row.name, row.number, row.department, row.place) if part
        )


class JobDoneForm(StoreForm):
    work_done = forms.CharField(max_length=250, label=_("What was done"))
    done_by_name = forms.CharField(max_length=120, label=_("Who did it"))
    cost = forms.DecimalField(
        min_value=0, max_digits=12, decimal_places=2, required=False, label=_("What it cost")
    )
    next_due_on = forms.DateField(required=False, label=_("Next service due"), **DATE)


class DisposeForm(StoreForm):
    how = forms.CharField(max_length=200, label=_("What happened to it"))
    sold_for = forms.DecimalField(
        min_value=0, max_digits=12, decimal_places=2, required=False, label=_("Sold for")
    )
    on = forms.DateField(label=_("On"), initial=timezone.localdate, **DATE)


class ContractForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = ServiceContract
        fields = [
            "supplier",
            "contract_no",
            "starts_on",
            "ends_on",
            "cost",
            "visits",
            "includes_parts",
            "phone",
            "assets",
            "note",
        ]
        widgets = {
            name: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
            for name in ("starts_on", "ends_on")
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assets"].queryset = Asset.objects.held()

    def clean(self):
        data = super().clean()
        start, end = data.get("starts_on"), data.get("ends_on")
        if start and end and end < start:
            self.add_error("ends_on", _("It ends before it begins."))
        return data
