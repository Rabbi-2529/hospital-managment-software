from django import forms
from django.contrib.auth import get_user_model
from django.utils.translation import gettext_lazy as _

from apps.masters.forms import TenantFormMixin
from apps.masters.models import Branch, Department
from apps.staff.models import Doctor

from .kit import REPORTS, reports_for
from .models import ReportSchedule
from .periods import PRESETS


class FilterForm(TenantFormMixin, forms.Form):
    """What a report is narrowed by. It reads from the address, so a report can be bookmarked."""

    preset = forms.ChoiceField(label=_("Dates"), choices=PRESETS, required=False)
    start = forms.DateField(label=_("From"), required=False, widget=forms.DateInput(attrs={"type": "date"}))
    end = forms.DateField(label=_("To"), required=False, widget=forms.DateInput(attrs={"type": "date"}))
    branch = forms.ModelChoiceField(
        label=_("Branch"), queryset=None, required=False, empty_label=_("All branches")
    )
    department = forms.ModelChoiceField(
        label=_("Department"), queryset=None, required=False, empty_label=_("All departments")
    )
    doctor = forms.ModelChoiceField(
        label=_("Doctor"), queryset=None, required=False, empty_label=_("All doctors")
    )

    def __init__(self, *args, report, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["branch"].queryset = Branch.objects.usable()
        self.fields["department"].queryset = Department.objects.all()
        self.fields["doctor"].queryset = Doctor.objects.select_related("user")
        for name in ("department", "doctor"):
            if name not in report.takes:
                del self.fields[name]
        if not report.has_period:
            for name in ("preset", "start", "end"):
                del self.fields[name]


class ScheduleForm(TenantFormMixin, forms.ModelForm):
    report = forms.ChoiceField(label=_("Report"))

    class Meta:
        model = ReportSchedule
        fields = ["report", "often", "weekday", "branch", "file_kind", "people", "is_active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["report"].choices = [
            (str(group), [(row.key, row.title) for row in rows]) for group, rows in reports_for(self.actor)
        ]
        if self.instance.pk is None and self.initial.get("report") not in REPORTS:
            self.initial.pop("report", None)
        self.fields["branch"].queryset = Branch.objects.usable()
        self.fields["branch"].empty_label = _("All branches")
        self.fields["people"].queryset = (
            get_user_model().objects.filter(tenant=self.tenant, is_active=True).order_by("full_name")
        )
        self.fields["people"].help_text = _("Only members of staff who may open the report themselves.")

    def clean(self):
        data = super().clean()
        report = REPORTS.get(data.get("report"))
        if report and data.get("people"):
            barred = [user.full_name for user in data["people"] if not report.allows(user)]
            if barred:
                self.add_error(
                    "people", _("They may not see this report: %(who)s.") % {"who": ", ".join(barred)}
                )
        return data

    def save(self, commit=True):
        if self.instance.pk is None:
            self.instance.added_by = self.actor
        return super().save(commit)
