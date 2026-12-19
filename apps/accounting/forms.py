from django import forms
from django.core.exceptions import ValidationError
from django.forms import formset_factory
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.masters.forms import TenantFormMixin
from apps.masters.models import PaymentKind, PaymentMode

from . import chart
from .models import Account, AccountType, EntryKind, FundMove, MoneyEntry, MoveKind


def _modes(field):
    field.queryset = PaymentMode.objects.filter(is_active=True).exclude(kind=PaymentKind.CREDIT)
    field.empty_label = None


class HeadingForm(TenantFormMixin, forms.ModelForm):
    """An expense or income heading of the business's own; the accounts the books keep by
    themselves are not changed here."""

    class Meta:
        model = Account
        fields = ["name", "type", "code", "description", "is_active"]
        help_texts = {"code": _("Left empty, the next free code is given.")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["type"].choices = [(AccountType.EXPENSE, _("Expense")), (AccountType.INCOME, _("Income"))]
        self.fields["code"].required = False
        if self.instance.pk:
            self.fields["type"].disabled = True

    def clean_code(self):
        code = (self.cleaned_data.get("code") or "").strip()
        if code and Account.objects.filter(code=code).exclude(pk=self.instance.pk).exists():
            raise ValidationError(_("Another account has this code."))
        return code

    def save(self, commit=True):
        account = super().save(commit=False)
        account.tenant = self.tenant
        if not account.code:
            account.code = chart.next_heading_code(account.type)
        if commit:
            account.save()
        return account


class MoneyEntryForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = MoneyEntry
        fields = ["date", "account", "mode", "amount", "reference", "note"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, kind=EntryKind.EXPENSE, **kwargs):
        super().__init__(*args, **kwargs)
        self.kind = kind
        accounts = chart.headings(kind).filter(is_active=True)
        if kind == EntryKind.EXPENSE:
            # Paying what a supplier is owed is money out too, but not an expense.
            accounts = accounts | Account.objects.filter(system_key__in=chart.PAYABLE_BY_HAND)
            self.fields["account"].label = _("What for")
            self.fields["mode"].label = _("Paid from")
        else:
            self.fields["account"].label = _("What it is")
            self.fields["mode"].label = _("Paid into")
        self.fields["account"].queryset = accounts.order_by("code")
        self.fields["account"].label_from_instance = lambda account: account.label
        _modes(self.fields["mode"])

    def clean_date(self):
        day = self.cleaned_data["date"]
        if day > timezone.localdate():
            raise ValidationError(_("That day has not come yet."))
        return day


class FundMoveForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = FundMove
        fields = ["kind", "date", "from_mode", "to_mode", "amount", "note"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("from_mode", "to_mode"):
            _modes(self.fields[name])
            self.fields[name].required = False
            self.fields[name].empty_label = "--"

    def clean(self):
        data = super().clean()
        kind, source, target = data.get("kind"), data.get("from_mode"), data.get("to_mode")
        if kind in (MoveKind.TRANSFER, MoveKind.WITHDRAW) and source is None:
            self.add_error("from_mode", _("Say where the money came from."))
        if kind in (MoveKind.TRANSFER, MoveKind.DEPOSIT) and target is None:
            self.add_error("to_mode", _("Say where the money went."))
        if kind == MoveKind.TRANSFER and source is not None and source == target:
            self.add_error("to_mode", _("It cannot go to where it came from."))
        if kind == MoveKind.DEPOSIT:
            data["from_mode"] = None
        if kind == MoveKind.WITHDRAW:
            data["to_mode"] = None
        return data


class JournalForm(TenantFormMixin, forms.Form):
    date = forms.DateField(
        label=_("Date"), initial=timezone.localdate, widget=forms.DateInput(attrs={"type": "date"})
    )
    memo = forms.CharField(label=_("What it is"), max_length=250)


class JournalLineForm(forms.Form):
    account = forms.ModelChoiceField(queryset=Account.objects.none(), label=_("Account"), required=False)
    debit = forms.DecimalField(label=_("Debit"), max_digits=14, decimal_places=2, min_value=0, required=False)
    credit = forms.DecimalField(
        label=_("Credit"), max_digits=14, decimal_places=2, min_value=0, required=False
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["account"].queryset = (
            Account.objects.filter(is_active=True).select_related("mode").order_by("code")
        )
        self.fields["account"].widget.attrs["class"] = "form-control select2"
        for name in ("debit", "credit"):
            self.fields[name].widget.attrs.update({"class": "form-control num", "step": "0.01"})

    def clean(self):
        data = super().clean()
        if (data.get("debit") or data.get("credit")) and not data.get("account"):
            self.add_error("account", _("Choose the account."))
        return data


JournalLines = formset_factory(JournalLineForm, extra=6, max_num=30)


class PeriodForm(forms.Form):
    since = forms.DateField(label=_("From"), required=False, widget=forms.DateInput(attrs={"type": "date"}))
    until = forms.DateField(label=_("Until"), required=False, widget=forms.DateInput(attrs={"type": "date"}))

    def bounds(self):
        today = timezone.localdate()
        data = self.cleaned_data if self.is_valid() else {}
        until = data.get("until") or today
        since = data.get("since") or until.replace(day=1)
        return min(since, until), until
