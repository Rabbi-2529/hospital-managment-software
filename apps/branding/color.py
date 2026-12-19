"""Colour maths for the theme engine.

Used by the contrast guard (so a hospital cannot pick white-on-yellow and ship it),
by the dark-mode auto-derivation, and by the `hex_to_rgb` template filter that feeds
`--primary-rgb` for translucent overlays.
"""

from django.core.validators import RegexValidator

HEX_VALIDATOR = RegexValidator(
    regex=r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$",
    message="Enter a hex colour such as #0f766e.",
)

WCAG_AA_NORMAL = 4.5
WCAG_AA_LARGE = 3.0


def normalize_hex(value):
    value = (value or "").strip()
    if not value.startswith("#"):
        value = f"#{value}"
    if len(value) == 4:  # #abc -> #aabbcc
        value = "#" + "".join(ch * 2 for ch in value[1:])
    return value.lower()


def hex_to_rgb(value):
    value = normalize_hex(value)
    return tuple(int(value[i : i + 2], 16) for i in (1, 3, 5))


def rgb_to_hex(rgb):
    return "#" + "".join(f"{max(0, min(255, int(round(c)))):02x}" for c in rgb)


def relative_luminance(value):
    """WCAG 2.1 relative luminance."""

    def channel(c):
        c = c / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(c) for c in hex_to_rgb(value))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(fg, bg):
    """WCAG contrast ratio, 1.0 (identical) to 21.0 (black on white)."""
    light, dark = sorted((relative_luminance(fg), relative_luminance(bg)), reverse=True)
    return round((light + 0.05) / (dark + 0.05), 2)


def readable_text_on(background):
    """Black or white, whichever is legible on `background`."""
    return (
        "#ffffff"
        if contrast_ratio("#ffffff", background) >= contrast_ratio("#0f172a", background)
        else "#0f172a"
    )


def mix(value, other, weight=0.5):
    a, b = hex_to_rgb(value), hex_to_rgb(other)
    return rgb_to_hex([a[i] * (1 - weight) + b[i] * weight for i in range(3)])


def darken(value, amount=0.15):
    return mix(value, "#000000", amount)


def lighten(value, amount=0.15):
    return mix(value, "#ffffff", amount)


def adjust_for_contrast(fg, bg, target=WCAG_AA_NORMAL, steps=24):
    """Nudge `fg` until it reads legibly on `bg`. Returns a colour that actually passes.

    Both directions are tried, because a foreground already at one extreme cannot be
    pushed further that way: white text on a mid-tone orange is not fixed by making the
    white whiter, it is fixed by going dark. Whichever direction reaches the target with
    the smaller change wins, so the suggestion stays close to what was chosen. If neither
    direction gets there, fall back to plain black or white -- whichever is legible.

    This is what the appearance editor offers when someone picks an unreadable pair.
    """
    fg = normalize_hex(fg)
    if contrast_ratio(fg, bg) >= target:
        return fg

    for step in range(1, steps + 1):
        amount = step * 0.05
        for candidate in (darken(fg, amount), lighten(fg, amount)):
            if contrast_ratio(candidate, bg) >= target:
                return candidate
    return readable_text_on(bg)
