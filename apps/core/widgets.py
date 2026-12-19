"""Form widgets shared across apps."""

from django import forms
from django.forms.models import ModelChoiceIterator


class AjaxSelect(forms.Select):
    """A Select2 box that searches on the server, and renders only what is chosen.

    An ordinary `Select` over patients writes an `<option>` for every patient the
    hospital has ever registered, and then Select2 ignores all of them and asks the
    server anyway. Validation is unaffected: it uses the field's queryset, not the
    options on the page.
    """

    def __init__(self, url, placeholder="", min_length=2, attrs=None):
        super().__init__(
            {
                "class": "select2",
                "data-ajax-url": url,
                "data-placeholder": placeholder,
                "data-min-length": str(min_length),
                **(attrs or {}),
            }
        )

    def optgroups(self, name, value, attrs=None):
        chosen = [str(v) for v in value if v not in (None, "")]
        options = [self.create_option(name, "", "", not chosen, 0)]
        if chosen and isinstance(self.choices, ModelChoiceIterator):
            field = self.choices.field
            # A hand-edited post can hold anything; only a whole number is a key here.
            rows = field.queryset.filter(pk__in=[v for v in chosen if v.isdigit()])
            options += [
                self.create_option(
                    name, field.prepare_value(row), field.label_from_instance(row), True, index
                )
                for index, row in enumerate(rows, start=1)
            ]
        return [(None, options, 0)]


def search_on_server(field, url, placeholder="", min_length=2):
    """Turn an existing `ModelChoiceField` into an `AjaxSelect`, keeping its queryset."""
    required, choices = field.widget.is_required, field.choices
    field.widget = AjaxSelect(url, placeholder, min_length)
    field.widget.is_required = required
    field.widget.choices = choices
