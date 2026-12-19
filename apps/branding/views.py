import json

from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST
from django.views.generic import DeleteView, FormView, TemplateView, UpdateView

from apps.core.mixins import DashboardPermissionMixin

from . import presets
from .forms import PresetImportForm, SiteIdentityForm, ThemePresetForm, ThemeSettingForm
from .models import ThemePreset
from .services import clone_builtin, contrast_report, get_site_identity, get_theme_setting, resolve_branding


class IdentityView(DashboardPermissionMixin, UpdateView):
    """Hospital name, logos, letterhead and the legal block."""

    form_class = SiteIdentityForm
    template_name = "branding/identity.html"
    permission_required = "branding.change_siteidentity"
    success_url = reverse_lazy("branding:identity")
    page_title = _("Branding")
    page_subtitle = _("Your hospital's name, logos and the details printed on every document.")
    active_menu = "branding"
    breadcrumbs = [{"label": _("Settings")}, {"label": _("Branding")}]

    def get_object(self, queryset=None):
        return get_site_identity(self.request.tenant)

    def form_valid(self, form):
        messages.success(self.request, _("Branding updated. It is live now."))
        return super().form_valid(form)


class AppearanceView(DashboardPermissionMixin, UpdateView):
    """Pick the live palette, the default mode, and whether staff may choose their own."""

    form_class = ThemeSettingForm
    template_name = "branding/appearance.html"
    permission_required = "branding.change_themesetting"
    success_url = reverse_lazy("branding:appearance")
    page_title = _("Appearance")
    page_subtitle = _("One palette drives every screen, chart and printed report.")
    active_menu = "appearance"
    breadcrumbs = [{"label": _("Settings")}, {"label": _("Appearance")}]

    def get_object(self, queryset=None):
        return get_theme_setting(self.request.tenant)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        setting = self.object
        tokens = setting.tokens()
        context["tokens"] = tokens
        context["contrast_issues"] = contrast_report(tokens)
        context["builtin_presets"] = presets.BUILTIN_PRESETS
        context["own_presets"] = ThemePreset.objects.all()
        context["is_builtin_active"] = setting.preset_id is None
        context["active_label"] = setting.active_label
        return context

    def form_valid(self, form):
        messages.success(self.request, _("Appearance saved."))
        return super().form_valid(form)


class PresetListView(DashboardPermissionMixin, TemplateView):
    """The palette library: what ships with the system, and what this hospital made."""

    template_name = "branding/preset_list.html"
    permission_required = "branding.view_themepreset"
    page_title = _("Palette library")
    page_subtitle = _("Clone a built-in palette to make it your own.")
    active_menu = "presets"
    breadcrumbs = [{"label": _("Settings")}, {"label": _("Palette library")}]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        setting = get_theme_setting(self.request.tenant)
        context["builtins"] = [
            {
                "key": key,
                "label": data["label"],
                "tokens": data,
                "is_active": setting.preset_id is None and setting.builtin_key == key,
            }
            for key, data in presets.BUILTIN_PRESETS.items()
        ]
        context["own"] = [
            {"preset": preset, "tokens": preset.tokens(), "is_active": setting.preset_id == preset.pk}
            for preset in ThemePreset.objects.all()
        ]
        return context


class PresetUpdateView(DashboardPermissionMixin, UpdateView):
    """Edit one of this hospital's own palettes, with a live preview."""

    form_class = ThemePresetForm
    template_name = "branding/preset_form.html"
    permission_required = "branding.change_themepreset"
    page_title = _("Edit palette")
    active_menu = "presets"
    breadcrumbs = [{"label": _("Settings")}, {"label": _("Palette library")}, {"label": _("Edit")}]

    def get_queryset(self):
        return ThemePreset.objects.all()

    def get_success_url(self):
        return reverse("branding:preset_edit", args=[self.object.pk])

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        form = context["form"]
        tokens = form.token_values()
        context["tokens"] = tokens
        context["contrast_issues"] = contrast_report(tokens)
        return context

    def form_valid(self, form):
        response = super().form_valid(form)
        issues = contrast_report(self.object.tokens())
        if issues:
            messages.warning(
                self.request,
                _("Saved, but %(count)d colour pair(s) are hard to read. See the warnings below.")
                % {"count": len(issues)},
            )
        else:
            messages.success(self.request, _("Palette saved."))
        return response


class PresetDeleteView(DashboardPermissionMixin, DeleteView):
    model = ThemePreset
    template_name = "branding/preset_confirm_delete.html"
    permission_required = "branding.delete_themepreset"
    success_url = reverse_lazy("branding:preset_list")
    page_title = _("Delete palette")
    active_menu = "presets"

    def get_queryset(self):
        return ThemePreset.objects.all()


class PresetImportView(DashboardPermissionMixin, FormView):
    form_class = PresetImportForm
    template_name = "branding/preset_import.html"
    permission_required = "branding.add_themepreset"
    success_url = reverse_lazy("branding:preset_list")
    page_title = _("Import palette")
    active_menu = "presets"

    def form_valid(self, form):
        tokens = {
            k: v for k, v in presets.BUILTIN_PRESETS[presets.DEFAULT_PRESET_KEY].items() if k != "label"
        }
        tokens.update(form.cleaned_data["payload"])
        ThemePreset.objects.create(tenant=self.request.tenant, name=form.cleaned_data["name"], **tokens)
        messages.success(self.request, _("Palette imported."))
        return super().form_valid(form)


@require_POST
def clone_preset(request, key):
    """Copy a built-in palette into something this hospital owns and can edit."""
    if not request.user.has_perm("branding.add_themepreset") or request.tenant is None:
        return JsonResponse({"error": "forbidden"}, status=403)
    try:
        preset = clone_builtin(request.tenant, key)
    except ValueError:
        messages.error(request, _("Unknown palette."))
        return redirect("branding:preset_list")
    messages.success(request, _("Copied to '%(name)s'. Edit it freely.") % {"name": preset.name})
    return redirect("branding:preset_edit", pk=preset.pk)


@require_POST
def activate_preset(request):
    """Make a palette live from the library screen."""
    if not request.user.has_perm("branding.change_themesetting") or request.tenant is None:
        return JsonResponse({"error": "forbidden"}, status=403)
    setting = get_theme_setting(request.tenant)
    builtin = request.POST.get("builtin_key")
    preset_id = request.POST.get("preset_id")
    if preset_id:
        preset = get_object_or_404(ThemePreset.objects.all(), pk=preset_id)
        setting.preset = preset
        label = preset.name
    elif builtin in presets.BUILTIN_PRESETS:
        setting.preset = None
        setting.builtin_key = builtin
        label = presets.BUILTIN_PRESETS[builtin]["label"]
    else:
        messages.error(request, _("Unknown palette."))
        return redirect("branding:preset_list")
    setting.save()
    messages.success(request, _("'%(name)s' is now live.") % {"name": label})
    return redirect("branding:preset_list")


def export_preset(request, pk):
    """Download a palette as JSON so it can be moved between installations."""
    if not request.user.is_authenticated or request.tenant is None:
        return JsonResponse({"error": "forbidden"}, status=403)
    preset = get_object_or_404(ThemePreset.objects.all(), pk=pk)
    payload = {k: str(v) for k, v in preset.tokens().items()}
    response = HttpResponse(json.dumps(payload, indent=2), content_type="application/json")
    response["Content-Disposition"] = f'attachment; filename="{slugify(preset.name)}.json"'
    return response


def preview_tokens(request):
    """Resolved tokens for the current hospital, for the Chart.js bridge and tests."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "forbidden"}, status=403)
    resolved = resolve_branding(tenant=getattr(request, "tenant", None), user=request.user)
    return JsonResponse({"mode": resolved.mode, "tokens": {k: str(v) for k, v in resolved.theme.items()}})
