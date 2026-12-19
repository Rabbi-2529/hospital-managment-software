"""Forms for staff records, attendance, leave and pay."""

from django import forms
from django.contrib.auth import get_user_model
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.widgets import AjaxSelect
from apps.masters.forms import TenantFormMixin
from apps.masters.models import Branch, Department, Designation, PaymentKind, PaymentMode, Shift

from .models import (
    Contract,
    Employee,
    ExitKind,
    HowMuch,
    LeaveType,
    LoanKind,
    PayItem,
    PayKind,
    SalaryReason,
    SalaryStructure,
    StaffDocument,
)

DATE = {"widget": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}
MONTH = {
    "widget": forms.TextInput(attrs={"type": "month"}),
    "input_formats": ["%Y-%m", "%Y-%m-%d"],
}
MONEY = {"max_digits": 14, "decimal_places": 2, "min_value": 0}


def person_picker():
    return AjaxSelect("/select2/employee/", _("Find somebody by name, number or phone..."), min_length=1)


def ways_to_pay():
    return PaymentMode.objects.active().exclude(kind=PaymentKind.CREDIT)


class HrForm(TenantFormMixin, forms.Form):
    """Pickers are filled when the form is made, with a hospital active."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        sources = {
            "employee": lambda: Employee.objects.here(),
            "leave_type": lambda: LeaveType.objects.active(),
            "structure": lambda: SalaryStructure.objects.active(),
            "item": lambda: PayItem.objects.active(),
            "mode": ways_to_pay,
            "branch": lambda: Branch.objects.usable(),
            "department": lambda: Department.objects.active(),
        }
        for name, source in sources.items():
            if isinstance(self.fields.get(name), forms.ModelChoiceField):
                self.fields[name].queryset = source()


class EmployeeForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = Employee
        fields = [
            "full_name",
            "number",
            "gender",
            "date_of_birth",
            "phone",
            "email",
            "nid",
            "blood_group",
            "address",
            "home_address",
            "emergency_name",
            "emergency_phone",
            "branch",
            "department",
            "designation",
            "kind",
            "joined_on",
            "confirmed_on",
            "manager",
            "user",
            "shift",
            "weekly_off",
            "follows_roster",
            "device_id",
            "mode",
            "bank_name",
            "bank_account",
        ]
        widgets = {
            name: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
            for name in ("date_of_birth", "joined_on", "confirmed_on")
        } | {"manager": person_picker()}

    GROUPS = [
        (_("Who they are"), ["full_name", "number", "gender", "date_of_birth", "nid", "blood_group"]),
        (
            _("How to reach them"),
            ["phone", "email", "address", "home_address", "emergency_name", "emergency_phone"],
        ),
        (
            _("Their job"),
            [
                "branch",
                "department",
                "designation",
                "kind",
                "joined_on",
                "confirmed_on",
                "manager",
                "user",
            ],
        ),
        (_("Their hours"), ["shift", "weekly_off", "follows_roster", "device_id"]),
        (_("How they are paid"), ["mode", "bank_name", "bank_account"]),
    ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["number"].help_text = _("Blank gives them the next one.")
        self.fields["branch"].queryset = Branch.objects.usable()
        self.fields["department"].queryset = Department.objects.active()
        self.fields["designation"].queryset = Designation.objects.active()
        self.fields["shift"].queryset = Shift.objects.active()
        self.fields["mode"].queryset = ways_to_pay()
        self.fields["manager"].queryset = Employee.objects.here().exclude(pk=self.instance.pk)
        taken = Employee.objects.exclude(pk=self.instance.pk).filter(user__isnull=False)
        self.fields["user"].queryset = (
            get_user_model()
            .objects.filter(tenant=self.tenant)
            .exclude(pk__in=taken.values("user"))
            .order_by("full_name")
        )

    @property
    def groups(self):
        return [(title, [self[name] for name in names]) for title, names in self.GROUPS]


class ContractForm(HrForm):
    kind = forms.ChoiceField(label=_("Kind"), choices=Contract._meta.get_field("kind").choices)
    starts_on = forms.DateField(label=_("From"), **DATE)
    ends_on = forms.DateField(
        label=_("Until"), required=False, help_text=_("Blank if it has no end."), **DATE
    )
    terms = forms.CharField(label=_("Terms"), required=False, widget=forms.Textarea(attrs={"rows": 3}))
    file = forms.FileField(label=_("Signed copy"), required=False, help_text=_("A picture or a PDF."))


class DocumentForm(HrForm):
    title = forms.CharField(label=_("Title"), max_length=120)
    kind = forms.ChoiceField(label=_("Kind"), choices=StaffDocument._meta.get_field("kind").choices)
    file = forms.FileField(label=_("File"), help_text=_("A picture or a PDF."))
    expires_on = forms.DateField(label=_("Valid until"), required=False, **DATE)


class ExitForm(HrForm):
    left_on = forms.DateField(label=_("Last day"), initial=timezone.localdate, **DATE)
    kind = forms.ChoiceField(label=_("How"), choices=ExitKind.choices)
    note = forms.CharField(label=_("Note"), required=False, max_length=250)


class ReasonForm(HrForm):
    reason = forms.CharField(label=_("Why"), max_length=200)


class AdjustForm(HrForm):
    leave_type = forms.ModelChoiceField(queryset=None, label=_("Kind"))
    year = forms.IntegerField(label=_("Year"), min_value=2000, max_value=2100)
    days = forms.DecimalField(
        label=_("Days"), max_digits=5, decimal_places=1, help_text=_("Below nought takes days away.")
    )
    reason = forms.CharField(label=_("Why"), max_length=200)


class LeaveForm(HrForm):
    leave_type = forms.ModelChoiceField(queryset=None, label=_("Kind"))
    from_date = forms.DateField(label=_("From"), **DATE)
    to_date = forms.DateField(
        label=_("To"), required=False, help_text=_("The last day away. Blank for one day."), **DATE
    )
    is_half_day = forms.BooleanField(label=_("Half a day"), required=False)
    reason = forms.CharField(label=_("Why"), max_length=250)


class LeaveForForm(LeaveForm):
    """HR writing it down for somebody who does not sign in."""

    employee = forms.ModelChoiceField(queryset=None, label=_("Who"), widget=person_picker())
    field_order = ["employee", "leave_type", "from_date", "to_date", "is_half_day", "reason"]


class ImportForm(HrForm):
    file = forms.FileField(label=_("The log from the attendance machine (CSV)"))


# --------------------------------------------------------------------------- pay


class SalaryForm(HrForm):
    structure = forms.ModelChoiceField(queryset=None, label=_("Salary structure"))
    basic = forms.DecimalField(label=_("New basic"), required=False, **MONEY)
    percent = forms.DecimalField(
        label=_("or a raise of (%)"),
        required=False,
        min_value=-50,
        max_value=200,
        max_digits=5,
        decimal_places=2,
    )
    starts_on = forms.DateField(label=_("From"), **DATE)
    reason = forms.ChoiceField(label=_("Why"), choices=SalaryReason.choices)
    note = forms.CharField(label=_("Note"), required=False, max_length=200)


class StructureForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = SalaryStructure
        fields = ["name", "code", "pays_overtime", "overtime_times", "hours_per_month", "is_active"]


class StructureLineForm(HrForm):
    item = forms.ModelChoiceField(queryset=None, label=_("Pay item"))
    value = forms.DecimalField(label=_("How much"), **MONEY)
    how = forms.ChoiceField(label=_("Of what"), choices=HowMuch.choices)


class LoanForm(HrForm):
    employee = forms.ModelChoiceField(queryset=None, label=_("Who"), widget=person_picker())
    kind = forms.ChoiceField(label=_("Kind"), choices=LoanKind.choices, initial=LoanKind.ADVANCE)
    amount = forms.DecimalField(label=_("Amount"), **MONEY)
    instalment = forms.DecimalField(label=_("Taken off each month"), **MONEY)
    first_month = forms.DateField(label=_("Starting with the salary of"), **MONTH)
    reason = forms.CharField(label=_("Why"), max_length=200)


class NoteForm(HrForm):
    note = forms.CharField(label=_("Note, or why it is refused"), required=False, max_length=200)


class GiveForm(HrForm):
    mode = forms.ModelChoiceField(queryset=None, label=_("Paid by"))
    reference = forms.CharField(label=_("Cheque or transaction number"), required=False, max_length=60)
    given_on = forms.DateField(label=_("On"), initial=timezone.localdate, **DATE)


class RepayForm(HrForm):
    amount = forms.DecimalField(label=_("Amount"), **MONEY)
    paid_on = forms.DateField(label=_("On"), initial=timezone.localdate, **DATE)
    note = forms.CharField(label=_("Note"), required=False, max_length=200)


class RunForm(HrForm):
    branch = forms.ModelChoiceField(queryset=None, label=_("Branch"))
    month = forms.DateField(label=_("Month"), **MONTH)


class PayForm(HrForm):
    mode = forms.ModelChoiceField(queryset=None, label=_("Paid by"))
    reference = forms.CharField(label=_("Cheque or transaction number"), required=False, max_length=60)
    paid_on = forms.DateField(label=_("On"), initial=timezone.localdate, **DATE)


class SlipLineForm(HrForm):
    label = forms.CharField(
        label=_("What for"), max_length=120, help_text=_("A festival bonus, a fine, leave paid out.")
    )
    kind = forms.ChoiceField(label=_("Which way"), choices=PayKind.choices)
    amount = forms.DecimalField(label=_("Amount"), **MONEY)
