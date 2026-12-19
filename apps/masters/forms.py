"""Forms for the master lists, built from the registry.

Writing nineteen near-identical `ModelForm`s by hand would mean nineteen places to
forget a CSS class or a tenant filter. The factory below reads a spec and produces a
form whose relation fields are already restricted to the signed-in hospital.
"""

from django import forms
from django.core.exceptions import ValidationError
from django.forms import modelform_factory
from django.utils.translation import gettext_lazy as _

from .models import Branch, DocumentSeries

TEXT_WIDGETS = (
    forms.TextInput,
    forms.EmailInput,
    forms.PasswordInput,
    forms.NumberInput,
    forms.URLInput,
    forms.Textarea,
    forms.DateInput,
    forms.TimeInput,
)


def style(form):
    """Give every widget the classes the stylesheet expects.

    Done once, here, rather than on each field of each form: the one that gets missed
    is the one that renders unstyled on a screen nobody opened before release.
    """
    for field in form.fields.values():
        widget = field.widget
        if isinstance(widget, forms.CheckboxInput):
            widget.attrs.setdefault("class", "form-check-input")
        elif isinstance(widget, forms.Select):
            existing = widget.attrs.get("class", "")
            widget.attrs["class"] = f"{existing} form-select".strip()
        elif isinstance(widget, TEXT_WIDGETS):
            widget.attrs.setdefault("class", "form-control")
        if isinstance(widget, forms.DateInput):
            widget.input_type = "date"
        if isinstance(widget, forms.TimeInput):
            widget.input_type = "time"
    return form


class NoDuplicatesMixin:
    """Says "another one has that name" instead of crashing on it.

    Every "one per hospital" rule includes the hospital, which no form shows. Django
    leaves out any rule with a field the form does not have, so without this the first
    anybody hears of a second "Square" is the database refusing it, on an error page.
    """

    def _post_clean(self):
        super()._post_clean()
        if not isinstance(self, forms.ModelForm) or self.errors or self.tenant is None:
            return
        if not hasattr(self.instance, "tenant_id"):
            return
        if self.instance.tenant_id is None:
            self.instance.tenant = self.tenant
        for rule in self.instance._meta.constraints:
            fields = getattr(rule, "fields", ())
            named = [name for name in fields if name in self.fields]
            # A rule about something the view fills in later cannot be checked yet, and one
            # that hangs on the state of the record ("one open admission each") belongs to
            # the service, which has a better way of putting it.
            filled = all(getattr(self.instance, self._column(name)) is not None for name in fields)
            condition = getattr(rule, "condition", None)
            ours = condition is None or condition.referenced_base_fields <= set(self.fields)
            if "tenant" not in fields or not named or not filled or not ours:
                continue
            try:
                rule.validate(type(self.instance), self.instance)
            except ValidationError:
                self.add_error(
                    named[-1],
                    _("Another %(thing)s already has this %(field)s.")
                    % {
                        "thing": self.instance._meta.verbose_name,
                        "field": str(self.fields[named[-1]].label).lower(),
                    },
                )

    def _column(self, name):
        return self.instance._meta.get_field(name).attname


class MasterFormMixin(NoDuplicatesMixin):
    """Keeps every relation field inside the signed-in hospital.

    The scoped manager already does this for anything reached through `objects`, but a
    `ModelChoiceField` built by `modelform_factory` uses the model's *default* manager
    at class-definition time. Re-pointing it per instance is what makes the dropdown
    agree with the table underneath it.
    """

    def __init__(self, *args, tenant=None, branch=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant
        for field in self.fields.values():
            if isinstance(field, forms.ModelChoiceField):
                model = field.queryset.model
                queryset = model.objects.all()
                if any(f.name == "tenant" for f in model._meta.get_fields()) and tenant is not None:
                    queryset = queryset.filter(tenant=tenant)
                if hasattr(queryset, "visible"):
                    queryset = queryset.visible()
                field.queryset = queryset
                field.widget.attrs.setdefault("data-placeholder", _("Choose..."))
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


_CACHE: dict[str, type] = {}


def form_for(spec):
    """The form class for a master, built once and reused."""
    if spec.slug not in _CACHE:
        _CACHE[spec.slug] = modelform_factory(
            spec.model, form=type("_Base", (MasterFormMixin, forms.ModelForm), {}), fields=spec.form_fields
        )
    return _CACHE[spec.slug]


class ImportForm(forms.Form):
    """Upload a filled-in template."""

    file = forms.FileField(
        label=_("Spreadsheet"),
        help_text=_("An .xlsx or .csv file with the same columns as the template."),
        widget=forms.ClearableFileInput(attrs={"class": "form-control", "accept": ".xlsx,.csv"}),
    )
    update_existing = forms.BooleanField(
        label=_("Update rows that already exist"),
        required=False,
        initial=True,
        help_text=_("Matched on the code, or on the name where there is no code."),
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    MAX_BYTES = 5 * 1024 * 1024

    def clean_file(self):
        upload = self.cleaned_data["file"]
        name = (upload.name or "").lower()
        if not name.endswith((".xlsx", ".csv")):
            raise forms.ValidationError(_("Upload an .xlsx or .csv file."))
        if upload.size > self.MAX_BYTES:
            raise forms.ValidationError(_("That file is larger than 5 MB. Split it and try again."))
        return upload


class ServicePriceForm(forms.Form):
    """One branch's price for a service, set from the service's own page."""

    branch = forms.ModelChoiceField(queryset=Branch.objects.none(), label=_("Branch"))
    price = forms.DecimalField(label=_("Price"), min_value=0, max_digits=12, decimal_places=2)
    effective_from = forms.DateField(label=_("In force from"))

    def __init__(self, *args, tenant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["branch"].queryset = Branch.objects.filter(tenant=tenant).alive()
        style(self)


class DocumentSeriesForm(MasterFormMixin, forms.ModelForm):
    class Meta:
        model = DocumentSeries
        fields = [
            "branch",
            "key",
            "prefix",
            "suffix",
            "padding",
            "next_number",
            "include_year",
            "include_branch_code",
            "separator",
            "reset_cycle",
        ]

    def clean(self):
        data = super().clean()
        # Changing the next number downwards is how a hospital ends up with two bills
        # carrying the same number, so make them mean it.
        if self.instance.pk and data.get("next_number", 0) < self.instance.next_number:
            self.add_error(
                "next_number",
                _(
                    "That is lower than the current next number (%(current)s), so numbers "
                    "already issued would be handed out again."
                )
                % {"current": self.instance.next_number},
            )
        return data


class TenantFormMixin(NoDuplicatesMixin):
    """Scopes relation fields to this hospital and styles the widgets."""

    def __init__(self, *args, tenant=None, branch=None, actor=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant
        self.branch = branch
        self.actor = actor
        for field in self.fields.values():
            if isinstance(field, (forms.ModelChoiceField, forms.ModelMultipleChoiceField)):
                # Declared with no queryset: the form sets its own, where there is a
                # hospital to set it for.
                if field.queryset is not None:
                    model = field.queryset.model
                    queryset = model.objects.all()
                    if any(f.name == "tenant" for f in model._meta.get_fields()) and tenant is not None:
                        queryset = queryset.filter(tenant=tenant)
                    if hasattr(queryset, "visible"):
                        queryset = queryset.visible()
                    field.queryset = queryset
                css = field.widget.attrs.get("class", "")
                if "select2" not in css and not isinstance(field.widget, forms.CheckboxSelectMultiple):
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
