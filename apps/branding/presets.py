"""Built-in colour palettes.

These live in code, not in the database: they are version-controlled, need no migration
to adjust, and are identical for every hospital. A hospital that wants its own palette
clones a built-in into a `ThemePreset` row it owns (see `services.clone_builtin`).

Every value here is a *token*. No stylesheet in this project may contain a literal
colour -- it reads `var(--token)` instead, so swapping a palette restyles tables,
dropdowns, calendars, charts and printed PDFs at once.
"""

# Shared light-mode surfaces. A preset overrides only what makes it distinctive.
_LIGHT_BASE = {
    "secondary": "#64748b",
    "accent": "#f59e0b",
    "success": "#16a34a",
    "info": "#0284c7",
    "warning": "#d97706",
    "danger": "#dc2626",
    "body_bg": "#f5f7fa",
    "surface_bg": "#ffffff",
    "surface_alt_bg": "#f8fafc",
    "border_color": "#e2e8f0",
    "text_primary": "#0f172a",
    "text_muted": "#64748b",
    "text_inverse": "#ffffff",
    "topbar_bg": "#ffffff",
    "topbar_text": "#0f172a",
    "sidebar_text": "#cbd5e1",
    "sidebar_active_text": "#ffffff",
    "dark_body_bg": "#0b1120",
    "dark_surface_bg": "#111827",
    "dark_surface_alt_bg": "#1f2937",
    "dark_border_color": "#1f2937",
    "dark_text_primary": "#e5e7eb",
    "dark_text_muted": "#9ca3af",
    "dark_sidebar_bg": "#0b1120",
    "dark_sidebar_text": "#9ca3af",
    "dark_topbar_bg": "#111827",
    "border_radius": "0.5",
    "font_family": "Inter",
    "font_size_base": "0.95",
    "sidebar_width": 260,
    "density": "comfortable",
    "shadow_strength": "soft",
}


def _preset(**overrides):
    data = dict(_LIGHT_BASE)
    data.update(overrides)
    # Sensible derivations so a palette never has to spell out everything.
    data.setdefault("sidebar_active_bg", data["primary"])
    data.setdefault("sidebar_border", data["sidebar_bg"])
    data.setdefault("dark_sidebar_active_bg", data["primary"])
    return data


BUILTIN_PRESETS = {
    "clinical-teal": _preset(
        label="Clinical Teal",
        primary="#0f766e",
        primary_hover="#0d6259",
        primary_subtle="#ccfbf1",
        sidebar_bg="#0f3b38",
    ),
    "medical-blue": _preset(
        label="Medical Blue",
        primary="#1d4ed8",
        primary_hover="#1941ac",
        primary_subtle="#dbeafe",
        sidebar_bg="#15233f",
    ),
    "royal-indigo": _preset(
        label="Royal Indigo",
        primary="#4f46e5",
        primary_hover="#4338ca",
        primary_subtle="#e0e7ff",
        sidebar_bg="#1e1b4b",
    ),
    "studio-violet": _preset(
        label="Studio Violet",
        primary="#7c3aed",
        primary_hover="#6d28d9",
        primary_subtle="#ede9fe",
        accent="#a78bfa",
        sidebar_bg="#0c0a14",
        dark_body_bg="#050505",
        dark_surface_bg="#0e0e12",
        dark_surface_alt_bg="#16161c",
        dark_border_color="#1f1f27",
        dark_sidebar_bg="#050505",
        dark_topbar_bg="#0e0e12",
    ),
    "emerald-care": _preset(
        label="Emerald Care",
        # #059669 gave white text only 3.77:1 on buttons; this reaches 5.48:1.
        primary="#047857",
        primary_hover="#036049",
        primary_subtle="#d1fae5",
        sidebar_bg="#06281f",
        accent="#0ea5e9",
    ),
    "slate-pro": _preset(
        label="Slate Pro",
        primary="#334155",
        primary_hover="#1e293b",
        primary_subtle="#e2e8f0",
        sidebar_bg="#1e293b",
        accent="#0891b2",
    ),
    "crimson": _preset(
        label="Crimson Care",
        primary="#be123c",
        primary_hover="#9f1239",
        primary_subtle="#ffe4e6",
        sidebar_bg="#3f0a19",
    ),
    "sunset": _preset(
        label="Sunset",
        primary="#ea580c",
        primary_hover="#c2410c",
        primary_subtle="#ffedd5",
        sidebar_bg="#431407",
        accent="#0d9488",
        # A bright orange button needs a dark label, not a white one: white managed
        # only 3.56:1, this near-black reaches 4.63:1.
        text_inverse="#3b1206",
        sidebar_active_text="#3b1206",
    ),
    "midnight": _preset(
        label="Midnight",
        primary="#38bdf8",
        primary_hover="#0ea5e9",
        primary_subtle="#0c4a6e",
        body_bg="#0b1120",
        surface_bg="#111827",
        surface_alt_bg="#1f2937",
        border_color="#1f2937",
        text_primary="#e5e7eb",
        text_muted="#9ca3af",
        topbar_bg="#111827",
        topbar_text="#e5e7eb",
        sidebar_bg="#070d18",
        # Sky blue is deliberately light, so white-on-it was 2.14:1. Dark gets 8.79:1.
        text_inverse="#0b1120",
        sidebar_active_text="#0b1120",
    ),
    "mono-light": _preset(
        label="Mono Light",
        primary="#111827",
        primary_hover="#000000",
        primary_subtle="#e5e7eb",
        sidebar_bg="#111827",
        accent="#6b7280",
        shadow_strength="none",
    ),
    "high-contrast": _preset(
        label="High Contrast",
        primary="#0000c8",
        primary_hover="#000096",
        primary_subtle="#dcdcff",
        body_bg="#ffffff",
        surface_bg="#ffffff",
        border_color="#000000",
        text_primary="#000000",
        text_muted="#333333",
        sidebar_bg="#000000",
        sidebar_text="#ffffff",
        sidebar_active_bg="#0000c8",
        border_radius="0.13",  # ~2px: near-square corners. ThemePreset stores 2 decimals.
        shadow_strength="none",
    ),
}

DEFAULT_PRESET_KEY = "clinical-teal"

#: Every token a resolved theme is guaranteed to carry.
TOKEN_NAMES = tuple(k for k in BUILTIN_PRESETS[DEFAULT_PRESET_KEY] if k != "label")


def builtin_choices():
    return [(key, data["label"]) for key, data in BUILTIN_PRESETS.items()]
