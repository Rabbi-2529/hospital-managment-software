from django import forms
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from .keys import BadKey, read


class InstallForm(forms.Form):
    key = forms.CharField(
        label=gettext_lazy("Licence key"),
        widget=forms.Textarea(attrs={"rows": 4, "spellcheck": "false", "autocomplete": "off"}),
        help_text=gettext_lazy("Paste the whole key, starting HMS1. Line breaks in it do not matter."),
    )

    def clean_key(self):
        text = "".join(self.cleaned_data["key"].split())
        try:
            self.licence = read(text)
        except BadKey as exc:
            raise forms.ValidationError(_(str(exc))) from exc
        return text
