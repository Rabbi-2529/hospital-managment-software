"""Forms for doctors, their clinic hours, their time off and the rota."""

from django import forms
from django.contrib.auth import get_user_model
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context
from apps.masters.forms import TenantFormMixin
from apps.masters.models import Branch, Department, Designation, Service, Shift

from .models import Availability, CommissionRule, Doctor, Leave, RosterEntry, Speciality

User = get_user_model()


class DoctorForm(TenantFormMixin, forms.ModelForm):
    """A doctor is a staff user with a clinical profile, not a separate person.

    So the form picks an existing user rather than creating one: sign-in, roles and
    audit all hang off `accounts.User`, and a doctor who is not one of those would be
    a second kind of account to keep in step with the first.
    """

    class Meta:
        model = Doctor
        fields = [
            "user",
            "code",
            "registration_no",
            "department",
            "designation",
            "specialities",
            "qualifications",
            "experience_years",
            "consultation_fee",
            "followup_fee",
            "emergency_fee",
            "ward_visit_fee",
            "followup_days",
            "takes_appointments",
            "slot_minutes",
            "buffer_minutes",
            "max_per_slot",
            "show_on_website",
            "bio",
            "photo",
            "signature",
            "is_active",
        ]
        widgets = {
            "bio": forms.Textarea(attrs={"rows": 4}),
            "specialities": forms.SelectMultiple(attrs={"class": "select2"}),
        }

    GROUPS = {
        "who": [
            "user",
            "code",
            "registration_no",
            "department",
            "designation",
            "specialities",
            "qualifications",
            "experience_years",
            "is_active",
        ],
        "fees": ["consultation_fee", "followup_fee", "emergency_fee", "ward_visit_fee", "followup_days"],
        "booking": ["takes_appointments", "slot_minutes", "buffer_minutes", "max_per_slot"],
        "profile": ["show_on_website", "bio", "photo", "signature"],
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Only staff of this hospital, and only those who are not already a doctor --
        # the one-to-one would reject them anyway, with a far less helpful message.
        #
        # Under the tenant the form was *handed*, not whichever one happens to be
        # current. The form takes `tenant=` precisely so it does not depend on being
        # built inside a request, and `Doctor.objects` is fail-closed: outside one it
        # would have returned nothing and quietly excluded nobody. `tenant_context`
        # rather than an unscoped manager, so the scoping still applies -- it is just
        # pointed at the right hospital.
        with tenant_context(self.tenant):
            taken = list(Doctor.objects.values_list("user_id", flat=True))
        if self.instance.pk:
            taken = [pk for pk in taken if pk != self.instance.user_id]
        self.fields["user"].queryset = (
            User.objects.filter(tenant=self.tenant, is_active=True)
            .exclude(pk__in=taken)
            .order_by("full_name")
        )
        self.fields["department"].queryset = Department.objects.active()
        self.fields["designation"].queryset = Designation.objects.active()
        self.fields["specialities"].queryset = Speciality.objects.active()

    def _group(self, key):
        return [self[name] for name in self.GROUPS[key] if name in self.fields]

    @property
    def who_fields(self):
        return self._group("who")

    @property
    def fee_fields(self):
        return self._group("fees")

    @property
    def booking_fields(self):
        return self._group("booking")

    @property
    def profile_fields(self):
        return self._group("profile")

    def clean(self):
        data = super().clean()
        if data.get("buffer_minutes") and data.get("slot_minutes"):
            if data["buffer_minutes"] >= data["slot_minutes"]:
                self.add_error(
                    "buffer_minutes",
                    _("A gap longer than the consultation itself halves the clinic. Check it."),
                )
        return data


class AvailabilityForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = Availability
        fields = [
            "branch",
            "weekday",
            "starts_at",
            "ends_at",
            "slot_minutes",
            "max_per_slot",
            "valid_from",
            "valid_to",
            "note",
            "is_active",
        ]
        widgets = {
            "starts_at": forms.TimeInput(attrs={"type": "time"}),
            "ends_at": forms.TimeInput(attrs={"type": "time"}),
            "valid_from": forms.DateInput(attrs={"type": "date"}),
            "valid_to": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, doctor=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.doctor = doctor
        self.fields["branch"].queryset = Branch.objects.usable()
        if self.branch is not None and not self.instance.pk:
            self.fields["branch"].initial = self.branch
        self.fields["slot_minutes"].help_text = _("Leave blank to use the doctor's own setting.")
        self.fields["max_per_slot"].help_text = _("Leave blank to use the doctor's own setting.")


class LeaveForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = Leave
        fields = ["from_date", "to_date", "starts_at", "ends_at", "kind", "note"]
        widgets = {
            "from_date": forms.DateInput(attrs={"type": "date"}),
            "to_date": forms.DateInput(attrs={"type": "date"}),
            "starts_at": forms.TimeInput(attrs={"type": "time"}),
            "ends_at": forms.TimeInput(attrs={"type": "time"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["starts_at"].help_text = _("Leave both times blank for the whole day.")


class CommissionRuleForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = CommissionRule
        fields = ["basis", "service", "method", "value", "valid_from", "valid_to", "is_active"]
        widgets = {
            "valid_from": forms.DateInput(attrs={"type": "date"}),
            "valid_to": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["service"].queryset = Service.objects.active()
        self.fields["service"].required = False


class RosterEntryForm(TenantFormMixin, forms.ModelForm):
    class Meta:
        model = RosterEntry
        fields = ["user", "branch", "department", "shift", "on_date", "note"]
        widgets = {"on_date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = User.objects.filter(tenant=self.tenant, is_active=True).order_by(
            "full_name"
        )
        self.fields["branch"].queryset = Branch.objects.usable()
        self.fields["department"].queryset = Department.objects.active()
        self.fields["shift"].queryset = Shift.objects.active()
        if self.branch is not None and not self.instance.pk:
            self.fields["branch"].initial = self.branch
        if not self.instance.pk:
            self.fields["on_date"].initial = timezone.localdate()


class RosterBulkForm(TenantFormMixin, forms.Form):
    """Put one person on the same shift across a run of days.

    A rota is written a fortnight at a time, and a form that takes one day per click
    turns a ten-minute job into eighty of them.
    """

    user = forms.ModelChoiceField(queryset=User.objects.none(), label=_("Who"))
    branch = forms.ModelChoiceField(queryset=Branch.objects.none(), label=_("Branch"))
    department = forms.ModelChoiceField(
        queryset=Department.objects.none(), required=False, label=_("Department")
    )
    shift = forms.ModelChoiceField(queryset=Shift.objects.none(), label=_("Shift"))
    from_date = forms.DateField(label=_("From"), widget=forms.DateInput(attrs={"type": "date"}))
    to_date = forms.DateField(label=_("Until"), widget=forms.DateInput(attrs={"type": "date"}))
    weekdays = forms.MultipleChoiceField(
        label=_("Only on these days"),
        required=False,
        choices=[
            (0, _("Mon")),
            (1, _("Tue")),
            (2, _("Wed")),
            (3, _("Thu")),
            (4, _("Fri")),
            (5, _("Sat")),
            (6, _("Sun")),
        ],
        widget=forms.CheckboxSelectMultiple,
        help_text=_("Leave empty for every day in the range."),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = User.objects.filter(tenant=self.tenant, is_active=True).order_by(
            "full_name"
        )
        self.fields["branch"].queryset = Branch.objects.usable()
        self.fields["department"].queryset = Department.objects.active()
        self.fields["shift"].queryset = Shift.objects.active()
        if self.branch is not None:
            self.fields["branch"].initial = self.branch

    def clean(self):
        data = super().clean()
        start, end = data.get("from_date"), data.get("to_date")
        if start and end:
            if end < start:
                self.add_error("to_date", _("That is before the first day."))
            elif (end - start).days > 92:
                self.add_error("to_date", _("Write at most a quarter of a rota at a time."))
        return data
