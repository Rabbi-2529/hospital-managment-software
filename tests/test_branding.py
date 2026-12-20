"""Phase 3 -- per-tenant branding and the theme engine.

The promise being tested: two hospitals on one installation look completely different,
neither can touch the other's palette, and changing a colour needs no code change.
"""

from django.core.cache import caches
from django.template import Context, Template
from django.urls import reverse

import pytest

from apps.branding import presets
from apps.branding.color import (
    WCAG_AA_NORMAL,
    adjust_for_contrast,
    contrast_ratio,
    hex_to_rgb,
    normalize_hex,
    readable_text_on,
)
from apps.branding.forms import ThemeSettingForm
from apps.branding.models import SiteIdentity, ThemePreset, ThemeSetting
from apps.branding.services import (
    clone_builtin,
    contrast_report,
    default_tokens,
    get_site_identity,
    get_theme_setting,
    resolve_branding,
)
from apps.core.tenancy import tenant_context

pytestmark = pytest.mark.django_db


class TestColourMaths:
    def test_contrast_of_black_on_white_is_the_maximum(self):
        assert contrast_ratio("#000000", "#ffffff") == 21.0

    def test_identical_colours_have_no_contrast(self):
        assert contrast_ratio("#0f766e", "#0f766e") == 1.0

    def test_short_hex_is_expanded(self):
        assert normalize_hex("#abc") == "#aabbcc"
        assert normalize_hex("0f766e") == "#0f766e"

    def test_hex_to_rgb(self):
        assert hex_to_rgb("#0f766e") == (15, 118, 110)

    def test_readable_text_picks_the_legible_option(self):
        assert readable_text_on("#0b1120") == "#ffffff"
        assert readable_text_on("#ffffff") == "#0f172a"

    def test_adjust_for_contrast_actually_reaches_the_target(self):
        fixed = adjust_for_contrast("#cccccc", "#ffffff")
        assert contrast_ratio(fixed, "#ffffff") >= WCAG_AA_NORMAL

    def test_adjust_leaves_an_already_readable_colour_alone(self):
        assert adjust_for_contrast("#000000", "#ffffff") == "#000000"


class TestBuiltinPalettes:
    def test_every_palette_defines_every_token(self):
        expected = set(presets.TOKEN_NAMES)
        for key, data in presets.BUILTIN_PRESETS.items():
            assert expected - set(data) == set(), f"{key} is missing tokens"

    def test_every_palette_is_a_valid_theme_preset(self, tenant_a):
        """A built-in must be clonable into a real row without validation errors."""
        with tenant_context(tenant_a):
            for key in presets.BUILTIN_PRESETS:
                preset = clone_builtin(tenant_a, key, name=f"copy-{key}")
                preset.full_clean(exclude=["tenant"])

    @pytest.mark.parametrize("key", list(presets.BUILTIN_PRESETS))
    def test_shipped_palettes_are_readable(self, key):
        """A palette we ship must not fail WCAG AA. Hospital screens get read at a distance."""
        tokens = {k: v for k, v in presets.BUILTIN_PRESETS[key].items() if k != "label"}
        assert contrast_report(tokens) == [], f"{key} ships with unreadable colour pairs"


class TestResolution:
    def test_no_tenant_falls_back_to_the_platform_identity(self, db):
        resolved = resolve_branding(tenant=None, user=None)
        assert resolved.site.site_name == "Hospital Management System"
        assert resolved.theme["primary"] == presets.BUILTIN_PRESETS["studio-violet"]["primary"]

    def test_the_platform_owner_chooses_the_colours_of_pages_with_no_hospital(self, db, client, tenant_a):
        """The console, the sign-in page and the public site follow the console's choice;
        a hospital keeps its own."""
        from apps.platform.models import PlatformIdentity

        PlatformIdentity.objects.create(palette="crimson")
        crimson = presets.BUILTIN_PRESETS["crimson"]["primary"]
        assert resolve_branding(tenant=None).theme["primary"] == crimson
        assert crimson in client.get(reverse("accounts:login")).content.decode()
        assert crimson in client.get(reverse("public:home")).content.decode()
        assert resolve_branding(tenant=tenant_a).theme["primary"] != crimson

    def test_identity_is_created_on_first_use_and_named_after_the_hospital(self, tenant_a):
        identity = get_site_identity(tenant_a)
        assert identity.site_name == tenant_a.name
        assert identity.tenant_id == tenant_a.pk

    def test_each_hospital_gets_its_own_identity(self, two_tenants):
        tenant_a, tenant_b = two_tenants
        a = get_site_identity(tenant_a)
        b = get_site_identity(tenant_b)
        assert a.pk != b.pk
        with tenant_context(tenant_a):
            assert SiteIdentity.objects.count() == 1
            assert SiteIdentity.objects.first().pk == a.pk

    def test_builtin_palette_resolves_to_its_tokens(self, tenant_a):
        setting = get_theme_setting(tenant_a)
        setting.builtin_key = "royal-indigo"
        setting.save()
        resolved = resolve_branding(tenant=tenant_a)
        assert resolved.theme["primary"] == presets.BUILTIN_PRESETS["royal-indigo"]["primary"]
        assert resolved.active_label == "Royal Indigo"

    def test_custom_preset_wins_over_the_builtin_key(self, tenant_a):
        with tenant_context(tenant_a):
            preset = clone_builtin(tenant_a, "crimson", name="Ward Red")
            preset.primary = "#123456"
            preset.save()
            setting = get_theme_setting(tenant_a)
            setting.preset = preset
            setting.save()
        assert resolve_branding(tenant=tenant_a).theme["primary"] == "#123456"

    def test_two_hospitals_render_different_palettes(self, two_tenants):
        tenant_a, tenant_b = two_tenants
        get_theme_setting(tenant_a).save()
        a_setting = get_theme_setting(tenant_a)
        a_setting.builtin_key = "clinical-teal"
        a_setting.save()
        b_setting = get_theme_setting(tenant_b)
        b_setting.builtin_key = "royal-indigo"
        b_setting.save()

        assert (
            resolve_branding(tenant=tenant_a).theme["primary"]
            != resolve_branding(tenant=tenant_b).theme["primary"]
        )


class TestUserOverride:
    def test_staff_choice_is_honoured_when_allowed(self, tenant_a, user_a):
        with tenant_context(tenant_a):
            preset = clone_builtin(tenant_a, "midnight", name="My Dark")
        user_a.theme_preset = preset
        user_a.theme_mode = "dark"
        user_a.save()

        resolved = resolve_branding(tenant=tenant_a, user=user_a)
        assert resolved.mode == "dark"
        assert resolved.theme["primary"] == preset.primary

    def test_staff_choice_is_ignored_when_the_hospital_forbids_it(self, tenant_a, user_a):
        setting = get_theme_setting(tenant_a)
        setting.allow_user_override = False
        setting.save()
        with tenant_context(tenant_a):
            preset = clone_builtin(tenant_a, "midnight", name="My Dark")
        user_a.theme_preset = preset
        user_a.theme_mode = "dark"
        user_a.save()

        resolved = resolve_branding(tenant=tenant_a, user=user_a)
        assert resolved.mode == setting.default_mode
        assert resolved.theme["primary"] != preset.primary

    def test_a_preset_from_another_hospital_is_refused(self, two_tenants, user_a):
        tenant_a, tenant_b = two_tenants
        with tenant_context(tenant_b):
            foreign = clone_builtin(tenant_b, "sunset", name="Not Yours")
        # Even with the FK forced, resolution must not paint tenant_a with it.
        user_a.theme_preset = foreign
        user_a.save()

        resolved = resolve_branding(tenant=tenant_a, user=user_a)
        assert resolved.theme["primary"] != foreign.primary


class TestCloning:
    def test_clone_creates_a_preset_the_hospital_owns(self, tenant_a):
        with tenant_context(tenant_a):
            preset = clone_builtin(tenant_a, "emerald-care")
            assert preset.tenant_id == tenant_a.pk
            assert preset.based_on == "emerald-care"
            assert preset.primary == presets.BUILTIN_PRESETS["emerald-care"]["primary"]

    def test_repeated_clones_get_distinct_names(self, tenant_a):
        with tenant_context(tenant_a):
            first = clone_builtin(tenant_a, "sunset")
            second = clone_builtin(tenant_a, "sunset")
            assert first.name != second.name

    def test_unknown_palette_is_rejected(self, tenant_a):
        with pytest.raises(ValueError):
            clone_builtin(tenant_a, "not-a-palette")

    def test_clones_are_invisible_to_other_hospitals(self, two_tenants):
        tenant_a, tenant_b = two_tenants
        with tenant_context(tenant_a):
            clone_builtin(tenant_a, "sunset", name="A Palette")
        with tenant_context(tenant_b):
            assert ThemePreset.objects.filter(name="A Palette").count() == 0


class TestContrastGuard:
    def test_unreadable_pair_is_reported_with_a_working_suggestion(self):
        tokens = dict(default_tokens())
        tokens["primary"] = "#ffffe0"  # near-white button with white label on it
        tokens["text_inverse"] = "#ffffff"
        issues = contrast_report(tokens)
        assert issues, "a white-on-pale-yellow button should be flagged"
        issue = next(i for i in issues if i["foreground"] == "text_inverse")
        assert contrast_ratio(issue["suggestion"], tokens["primary"]) >= WCAG_AA_NORMAL

    def test_a_sound_palette_raises_nothing(self):
        assert contrast_report(default_tokens()) == []


class TestTemplateLayer:
    def test_theme_root_style_emits_the_tokens(self, tenant_a):
        resolved = resolve_branding(tenant=tenant_a)
        rendered = Template("{% theme_root_style %}").render(Context({"theme": resolved.theme}))
        assert '<style id="theme-root">' in rendered
        assert f"--primary:{resolved.theme['primary']}" in rendered
        assert "--primary-rgb:" in rendered
        assert '[data-theme="dark"]' in rendered

    def test_logo_falls_back_to_a_wordmark_when_nothing_is_uploaded(self, tenant_a):
        identity = get_site_identity(tenant_a)
        rendered = Template('{% site_logo variant="light" %}').render(Context({"brand": identity}))
        assert "brand-wordmark" in rendered
        assert identity.wordmark in rendered

    def test_wordmark_is_built_from_the_hospital_name(self, tenant_a):
        identity = get_site_identity(tenant_a)
        identity.site_short_name = "Alpha General Hospital"
        assert identity.wordmark == "AGH"

    def test_hex_to_rgb_filter(self):
        rendered = Template("{{ value|hex_to_rgb }}").render(Context({"value": "#0f766e"}))
        assert rendered == "15, 118, 110"


class TestCacheInvalidation:
    def test_changing_a_palette_shows_on_the_next_request(self, tenant_a, settings):
        """The cache must not keep serving yesterday's colours."""
        settings.CACHES = {
            "default": {
                "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                "LOCATION": "invalidation",
            }
        }
        caches["default"].clear()

        setting = get_theme_setting(tenant_a)
        setting.builtin_key = "clinical-teal"
        setting.save()
        assert (
            resolve_branding(tenant=tenant_a).theme["primary"]
            == presets.BUILTIN_PRESETS["clinical-teal"]["primary"]
        )

        setting.builtin_key = "crimson"
        setting.save()  # post_save signal clears the cache
        assert (
            resolve_branding(tenant=tenant_a).theme["primary"]
            == presets.BUILTIN_PRESETS["crimson"]["primary"]
        )


class TestScreens:
    def test_branding_page_loads_and_saves(self, client, admin_a, tenant_a):
        client.force_login(admin_a)
        assert client.get(reverse("branding:identity")).status_code == 200

        response = client.post(
            reverse("branding:identity"),
            {
                "site_name": "Alpha Specialised Hospital",
                "site_short_name": "Alpha",
                "tagline": "Care first",
                "default_language": "en",
            },
        )
        assert response.status_code == 302
        assert get_site_identity(tenant_a).site_name == "Alpha Specialised Hospital"

    def test_appearance_page_switches_the_live_palette(self, client, admin_a, tenant_a):
        client.force_login(admin_a)
        assert client.get(reverse("branding:appearance")).status_code == 200

        response = client.post(
            reverse("branding:appearance"),
            {"active_palette": "builtin:royal-indigo", "default_mode": "light", "allow_user_override": "on"},
        )
        assert response.status_code == 302
        assert get_theme_setting(tenant_a).builtin_key == "royal-indigo"

    def test_palette_library_lists_builtins_and_own(self, client, admin_a, tenant_a):
        with tenant_context(tenant_a):
            clone_builtin(tenant_a, "sunset", name="Ward Orange")
        client.force_login(admin_a)
        response = client.get(reverse("branding:preset_list"))
        assert response.status_code == 200
        assert b"Ward Orange" in response.content
        assert b"Clinical Teal" in response.content

    def test_cloning_from_the_library_lands_in_the_editor(self, client, admin_a, tenant_a):
        client.force_login(admin_a)
        response = client.post(reverse("branding:preset_clone", args=["midnight"]))
        assert response.status_code == 302
        with tenant_context(tenant_a):
            preset = ThemePreset.objects.get(based_on="midnight")
        assert response["Location"] == reverse("branding:preset_edit", args=[preset.pk])

    def test_editing_a_palette_changes_what_the_page_renders(self, client, admin_a, tenant_a):
        with tenant_context(tenant_a):
            preset = clone_builtin(tenant_a, "medical-blue", name="House Blue")
            setting = get_theme_setting(tenant_a)
            setting.preset = preset
            setting.save()

        client.force_login(admin_a)
        payload = {name: str(value) for name, value in preset.tokens().items()}
        payload["name"] = "House Blue"
        payload["primary"] = "#aa0055"
        response = client.post(reverse("branding:preset_edit", args=[preset.pk]), payload)
        assert response.status_code == 302

        dashboard = client.get(reverse("core:dashboard"))
        assert b"--primary:#aa0055" in dashboard.content

    def test_a_hospital_cannot_open_another_hospitals_palette(self, client, admin_a, tenant_b):
        with tenant_context(tenant_b):
            foreign = clone_builtin(tenant_b, "sunset", name="Theirs")
        client.force_login(admin_a)
        assert client.get(reverse("branding:preset_edit", args=[foreign.pk])).status_code == 404

    def test_a_hospital_cannot_activate_another_hospitals_palette(self, two_tenants, tenant_a):
        tenant_a, tenant_b = two_tenants
        with tenant_context(tenant_b):
            foreign = clone_builtin(tenant_b, "sunset", name="Theirs")
        with tenant_context(tenant_a):
            form = ThemeSettingForm(
                data={"active_palette": f"preset:{foreign.pk}", "default_mode": "light"},
                instance=get_theme_setting(tenant_a),
            )
            assert not form.is_valid()
            assert "active_palette" in form.errors

    def test_export_returns_json_of_the_tokens(self, client, admin_a, tenant_a):
        with tenant_context(tenant_a):
            preset = clone_builtin(tenant_a, "slate-pro", name="Slate Copy")
        client.force_login(admin_a)
        response = client.get(reverse("branding:preset_export", args=[preset.pk]))
        assert response.status_code == 200
        assert response["Content-Type"] == "application/json"
        import json

        assert json.loads(response.content)["primary"] == preset.primary

    def test_import_rejects_unknown_tokens(self, client, admin_a):
        client.force_login(admin_a)
        response = client.post(
            reverse("branding:preset_import"),
            {"name": "Imported", "payload": '{"primary": "#112233", "nonsense": "#000000"}'},
        )
        assert response.status_code == 200
        assert b"Unknown tokens" in response.content

    def test_theme_settings_need_permission(self, client, user_a):
        client.force_login(user_a)  # no roles at all
        assert client.get(reverse("branding:appearance")).status_code == 403


def test_one_theme_setting_per_hospital(tenant_a):
    get_theme_setting(tenant_a)
    with tenant_context(tenant_a):
        assert ThemeSetting.objects.count() == 1
        get_theme_setting(tenant_a)
        assert ThemeSetting.objects.count() == 1
