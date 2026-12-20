from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.models import Permission
from django.utils.translation import gettext_lazy as _

from apps.branding.models import ThemePreset
from apps.core import uploads

from .models import Role, StaffProfile

User = get_user_model()


class EmailAuthenticationForm(AuthenticationForm):
    """Sign in with an email address rather than a username."""

    username = forms.EmailField(
        label=_("Email address"),
        widget=forms.EmailInput(attrs={"autofocus": True, "autocomplete": "email", "class": "form-control"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["password"].widget.attrs.update(
            {"class": "form-control", "autocomplete": "current-password"}
        )

    error_messages = {
        **AuthenticationForm.error_messages,
        "invalid_login": _("That email address and password do not match an account."),
    }

    #: Wrong passwords for one address, and tries from one place, in `SIGN_IN_WINDOW` seconds.
    WRONG_FOR_ONE, TRIES_FROM_ONE, SIGN_IN_WINDOW = 8, 40, 15 * 60

    def clean(self):
        from apps.core.throttle import address_of, count, forget, tries

        email = (self.data.get("username") or "").strip().lower()
        place = address_of(self.request) if self.request is not None else "unknown"
        keys = (f"sign-in:{email}", f"sign-in-from:{place}")
        if tries(keys[0]) >= self.WRONG_FOR_ONE or tries(keys[1]) >= self.TRIES_FROM_ONE:
            from .signals import record_blocked_login

            record_blocked_login(self.request, email)
            raise forms.ValidationError(
                _("Too many wrong tries. Wait a quarter of an hour, or reset the password."), code="throttled"
            )
        try:
            data = super().clean()
        except forms.ValidationError:
            for key in keys:
                count(key, self.SIGN_IN_WINDOW)
            raise
        forget(keys[0])
        return data


class UserForm(forms.ModelForm):
    """Create or edit a member of hospital staff."""

    password1 = forms.CharField(
        label=_("Password"),
        widget=forms.PasswordInput(attrs={"class": "form-control"}),
        required=False,
        help_text=_("Leave blank to keep the current password."),
    )
    password2 = forms.CharField(
        label=_("Confirm password"),
        widget=forms.PasswordInput(attrs={"class": "form-control"}),
        required=False,
    )

    class Meta:
        model = User
        fields = ["email", "full_name", "phone", "roles", "language", "is_active"]
        widgets = {
            "email": forms.EmailInput(attrs={"class": "form-control"}),
            "full_name": forms.TextInput(attrs={"class": "form-control"}),
            "phone": forms.TextInput(attrs={"class": "form-control"}),
            "roles": forms.SelectMultiple(
                attrs={"class": "form-select select2", "data-placeholder": _("Choose roles")}
            ),
            "language": forms.Select(attrs={"class": "form-select"}),
        }

    def __init__(self, *args, tenant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant
        # Set before validation, not in save(): User.clean() rejects a staff account with
        # no hospital, and the form has no `tenant` field to attach that error to.
        if tenant is not None and not self.instance.tenant_id:
            self.instance.tenant = tenant
        from django.conf import settings

        self.fields["language"].widget = forms.Select(
            choices=[("", _("Hospital default"))] + list(settings.LANGUAGES), attrs={"class": "form-select"}
        )
        self.fields["language"].required = False
        # Roles are per hospital; never offer another hospital's roles.
        self.fields["roles"].queryset = Role.objects.all()
        if self.instance.pk is None:
            self.fields["password1"].required = True
            self.fields["password1"].help_text = _("At least 10 characters.")
            self.fields["password2"].required = True

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get("password1"), cleaned.get("password2")
        if p1 or p2:
            if p1 != p2:
                self.add_error("password2", _("The two passwords do not match."))
            elif len(p1) < 10:
                self.add_error("password1", _("Use at least 10 characters."))
        return cleaned

    def save(self, commit=True):
        user = super().save(commit=False)
        if self.tenant is not None and not user.tenant_id:
            user.tenant = self.tenant
        password = self.cleaned_data.get("password1")
        if password:
            user.set_password(password)
        if commit:
            user.save()
            self.save_m2m()
        return user


class StaffProfileForm(forms.ModelForm):
    class Meta:
        model = StaffProfile
        fields = [
            "employee_code",
            "designation",
            "photo",
            "gender",
            "date_of_birth",
            "joining_date",
            "address",
            "emergency_contact_name",
            "emergency_contact_phone",
            "notes",
        ]
        widgets = {
            "employee_code": forms.TextInput(attrs={"class": "form-control"}),
            "designation": forms.TextInput(attrs={"class": "form-control"}),
            "gender": forms.Select(attrs={"class": "form-select"}),
            "date_of_birth": forms.DateInput(attrs={"class": "form-control", "type": "date"}),
            "joining_date": forms.DateInput(attrs={"class": "form-control", "type": "date"}),
            "address": forms.Textarea(attrs={"class": "form-control", "rows": 2}),
            "emergency_contact_name": forms.TextInput(attrs={"class": "form-control"}),
            "emergency_contact_phone": forms.TextInput(attrs={"class": "form-control"}),
            "notes": forms.Textarea(attrs={"class": "form-control", "rows": 2}),
        }


class RoleForm(forms.ModelForm):
    class Meta:
        model = Role
        fields = ["name", "description"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.TextInput(attrs={"class": "form-control"}),
        }

    def __init__(self, *args, tenant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        existing = Role.objects.filter(name__iexact=name)
        if self.instance.pk:
            existing = existing.exclude(pk=self.instance.pk)
        if existing.exists():
            raise forms.ValidationError(_("A role with this name already exists."))
        return name


class ProfileForm(forms.ModelForm):
    """What a staff member may change about themselves."""

    photo = forms.ImageField(
        label=_("Profile picture"),
        required=False,
        validators=[uploads.check_image],
        widget=forms.FileInput(attrs={"class": "form-control", "accept": "image/png,image/jpeg,image/webp"}),
        help_text=_("A square photo looks best. It shows next to your name at the top."),
    )
    remove_photo = forms.BooleanField(
        label=_("Remove my picture"),
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    class Meta:
        model = User
        fields = ["full_name", "phone", "language"]
        widgets = {
            "full_name": forms.TextInput(attrs={"class": "form-control"}),
            "phone": forms.TextInput(attrs={"class": "form-control"}),
            "language": forms.Select(attrs={"class": "form-select"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from django.conf import settings

        self.fields["language"].widget = forms.Select(
            choices=[("", _("Hospital default"))] + list(settings.LANGUAGES), attrs={"class": "form-select"}
        )
        self.fields["language"].required = False
        if not self.instance.tenant_id:
            # The picture lives on the staff record, which only hospital staff have.
            del self.fields["photo"], self.fields["remove_photo"]
        elif not self.instance.photo_url:
            del self.fields["remove_photo"]

    def save(self, commit=True):
        user = super().save(commit=commit)
        if commit and "photo" in self.fields:
            new = self.cleaned_data.get("photo")
            remove = self.cleaned_data.get("remove_photo")
            if new or remove:
                profile, _created = StaffProfile.objects.get_or_create(
                    user=user, defaults={"tenant_id": user.tenant_id}
                )
                profile.photo = new or None
                profile.save(update_fields=["photo"])
        return user


class ThemePreferenceForm(forms.ModelForm):
    """A staff member's own appearance choice, if the hospital allows it."""

    class Meta:
        model = User
        fields = ["theme_mode", "theme_preset"]
        widgets = {
            "theme_mode": forms.Select(attrs={"class": "form-select"}),
            "theme_preset": forms.Select(attrs={"class": "form-select"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["theme_mode"].choices = [("", _("Hospital default"))] + list(
            self.fields["theme_mode"].choices
        )[1:]
        self.fields["theme_preset"].queryset = ThemePreset.objects.all()
        self.fields["theme_preset"].empty_label = _("Hospital default")
        self.fields["theme_preset"].required = False


class PermissionMatrixForm(forms.Form):
    """Roles down the side, permissions across the top.

    Rendered by hand in the template as a grid of checkboxes named `perm_<role>_<perm>`.
    """

    def __init__(self, *args, roles=None, permissions=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.roles = list(roles or [])
        self.permissions = list(permissions or [])
        for role in self.roles:
            for permission in self.permissions:
                self.fields[f"perm_{role.pk}_{permission.pk}"] = forms.BooleanField(required=False)

    def apply(self):
        """Write the ticked boxes back to each role."""
        changed = 0
        for role in self.roles:
            wanted = {
                permission
                for permission in self.permissions
                if self.cleaned_data.get(f"perm_{role.pk}_{permission.pk}")
            }
            current = set(role.permissions.all())
            scope = set(self.permissions)
            # Only touch the permissions this screen showed; leave anything else alone.
            if (current & scope) != wanted:
                role.permissions.set((current - scope) | wanted)
                changed += 1
        return changed


def grouped_permissions():
    """Permissions for our own apps, grouped by module for the matrix header."""
    from django.conf import settings

    labels = {label.rsplit(".", 1)[-1] for label in settings.LOCAL_APPS}
    permissions = (
        Permission.objects.filter(content_type__app_label__in=labels)
        .select_related("content_type")
        .order_by("content_type__app_label", "content_type__model", "codename")
    )
    groups = {}
    for permission in permissions:
        key = permission.content_type.app_label
        groups.setdefault(key, []).append(permission)
    return groups
