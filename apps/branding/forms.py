from django import forms
from django.utils.translation import gettext_lazy as _

from . import presets
from .models import SiteIdentity, ThemePreset, ThemeSetting

BUILTIN_PREFIX = "builtin:"
PRESET_PREFIX = "preset:"

#: Field groups for the branding screen. Single source of truth: the form derives both
#: `Meta.fields` and its card layout from this, so a new field cannot appear on the form
#: without someone deciding which card it belongs in.
IDENTITY_GROUPS = (
    (_("Identity"), ["site_name", "site_short_name", "tagline", "default_language"]),
    (_("Logos"), ["logo_light", "logo_dark", "logo_icon", "favicon", "login_bg", "print_header"]),
    (_("Legal"), ["legal_name", "registration_no", "bin_vat_no", "license_no"]),
    (_("Contact"), ["address", "city", "country", "phone", "hotline", "email", "website"]),
    (_("Footer"), ["copyright_text", "footer_note"]),
)

#: Same idea for the palette editor: these are the tokens, grouped as the editor shows them.
PRESET_GROUPS = (
    (_("Brand"), ["primary", "primary_hover", "primary_subtle", "secondary", "accent"]),
    (_("Status"), ["success", "info", "warning", "danger"]),
    (
        _("Surfaces"),
        [
            "body_bg",
            "surface_bg",
            "surface_alt_bg",
            "border_color",
            "text_primary",
            "text_muted",
            "text_inverse",
        ],
    ),
    (
        _("Sidebar & topbar"),
        [
            "sidebar_bg",
            "sidebar_text",
            "sidebar_active_bg",
            "sidebar_active_text",
            "sidebar_border",
            "topbar_bg",
            "topbar_text",
        ],
    ),
    (
        _("Dark mode"),
        [
            "dark_body_bg",
            "dark_surface_bg",
            "dark_surface_alt_bg",
            "dark_border_color",
            "dark_text_primary",
            "dark_text_muted",
            "dark_sidebar_bg",
            "dark_sidebar_text",
            "dark_sidebar_active_bg",
            "dark_topbar_bg",
        ],
    ),
    (
        _("Shape & type"),
        ["border_radius", "font_family", "font_size_base", "sidebar_width", "density", "shadow_strength"],
    ),
)


def _flatten(groups):
    return [name for _label, names in groups for name in names]


class SiteIdentityForm(forms.ModelForm):
    """Name, logos and the legal block that appears on every printed document."""

    # Declared explicitly so a hospital can type "example.com" and get https, rather
    # than relying on a transitional setting Django is already deprecating.
    website = forms.URLField(
        label=_("website"),
        required=False,
        assume_scheme="https",
        widget=forms.URLInput(attrs={"class": "form-control", "placeholder": "example.com"}),
    )

    GROUPS = IDENTITY_GROUPS

    class Meta:
        model = SiteIdentity
        fields = _flatten(IDENTITY_GROUPS)
        widgets = {
            "address": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.ClearableFileInput):
                widget.attrs.setdefault("class", "form-control")
                widget.attrs.setdefault("accept", "image/*")
            elif isinstance(widget, forms.Textarea):
                widget.attrs.setdefault("class", "form-control")
            elif isinstance(widget, forms.CheckboxInput):
                widget.attrs.setdefault("class", "form-check-input")
            else:
                widget.attrs.setdefault("class", "form-control")

    def grouped_fields(self):
        for label, names in self.GROUPS:
            yield label, [self[name] for name in names if name in self.fields]


class ThemeSettingForm(forms.ModelForm):
    """Which palette is live, plus the light/dark default."""

    active_palette = forms.ChoiceField(
        label=_("Active palette"), widget=forms.Select(attrs={"class": "form-select"})
    )

    class Meta:
        model = ThemeSetting
        fields = ["default_mode", "allow_user_override", "rtl"]
        widgets = {
            "default_mode": forms.Select(attrs={"class": "form-select"}),
            "allow_user_override": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "rtl": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        own = list(ThemePreset.objects.all())
        self.fields["active_palette"].choices = [
            (
                _("Built-in"),
                [(f"{BUILTIN_PREFIX}{key}", data["label"]) for key, data in presets.BUILTIN_PRESETS.items()],
            ),
            (_("This hospital's palettes"), [(f"{PRESET_PREFIX}{p.pk}", p.name) for p in own]),
        ]
        if self.instance.pk:
            self.fields["active_palette"].initial = (
                f"{PRESET_PREFIX}{self.instance.preset_id}"
                if self.instance.preset_id
                else f"{BUILTIN_PREFIX}{self.instance.builtin_key}"
            )

    def clean_active_palette(self):
        value = self.cleaned_data["active_palette"]
        if value.startswith(PRESET_PREFIX):
            pk = value.removeprefix(PRESET_PREFIX)
            # Scoped manager: another hospital's preset simply does not exist here.
            if not ThemePreset.objects.filter(pk=pk).exists():
                raise forms.ValidationError(_("That palette is not available."))
        elif value.startswith(BUILTIN_PREFIX):
            if value.removeprefix(BUILTIN_PREFIX) not in presets.BUILTIN_PRESETS:
                raise forms.ValidationError(_("Unknown built-in palette."))
        else:
            raise forms.ValidationError(_("Choose a palette."))
        return value

    def save(self, commit=True):
        setting = super().save(commit=False)
        value = self.cleaned_data["active_palette"]
        if value.startswith(PRESET_PREFIX):
            setting.preset_id = int(value.removeprefix(PRESET_PREFIX))
        else:
            setting.preset = None
            setting.builtin_key = value.removeprefix(BUILTIN_PREFIX)
        if commit:
            setting.save()
        return setting


class ThemePresetForm(forms.ModelForm):
    """The palette editor: every token, grouped, with a live preview beside it."""

    GROUPS = PRESET_GROUPS

    class Meta:
        model = ThemePreset
        # Derived from PRESET_GROUPS so a token added to the model cannot slip onto
        # the editor without being placed in a group. `tenant` and `based_on` stay out.
        fields = ["name", *_flatten(PRESET_GROUPS)]

    #: Everything but the final "Shape & type" group is a colour.
    COLOR_FIELDS = set(_flatten(PRESET_GROUPS[:5]))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].widget.attrs.update({"class": "form-control"})
        for name in self.COLOR_FIELDS:
            if name in self.fields:
                self.fields[name].widget = forms.TextInput(
                    attrs={"type": "color", "class": "form-control form-control-color", "data-token": name}
                )
        for name in ("border_radius", "font_size_base", "sidebar_width"):
            self.fields[name].widget.attrs.update({"class": "form-control", "data-token": name})
        for name in ("font_family", "density", "shadow_strength"):
            css = "form-select" if name in ("density", "shadow_strength") else "form-control"
            self.fields[name].widget.attrs.update({"class": css, "data-token": name})

    def grouped_fields(self):
        for label, names in self.GROUPS:
            yield label, [self[name] for name in names if name in self.fields]

    def token_values(self):
        """What the live preview starts from."""
        return {name: self[name].value() for name in presets.TOKEN_NAMES if name in self.fields}


class PresetImportForm(forms.Form):
    """Restore a palette exported from another installation."""

    name = forms.CharField(
        label=_("Name"), max_length=60, widget=forms.TextInput(attrs={"class": "form-control"})
    )
    payload = forms.CharField(
        label=_("Palette JSON"),
        widget=forms.Textarea(
            attrs={"class": "form-control", "rows": 8, "placeholder": '{"primary": "#0f766e", ...}'}
        ),
    )

    def clean_payload(self):
        import json

        try:
            data = json.loads(self.cleaned_data["payload"])
        except json.JSONDecodeError as exc:
            raise forms.ValidationError(_("That is not valid JSON.")) from exc
        if not isinstance(data, dict):
            raise forms.ValidationError(_("Expected a JSON object of token values."))
        unknown = set(data) - set(presets.TOKEN_NAMES)
        if unknown:
            raise forms.ValidationError(
                _("Unknown tokens: %(names)s") % {"names": ", ".join(sorted(unknown))}
            )
        return data

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if ThemePreset.objects.filter(name__iexact=name).exists():
            raise forms.ValidationError(_("A palette with this name already exists."))
        return name
