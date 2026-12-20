"""Draws every app icon from one design: a white cross on the app's colour.

    python clients/tools/make_icons.py

Writes the web icons into static/icons/ and, where the native projects exist, their
launcher icons and splash screens. Run it again after changing a colour below.
"""

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
APPS = {
    # name: (background, darker edge)
    "staff": ((15, 118, 110), (13, 98, 89)),
    "patient": ((3, 105, 161), (7, 89, 133)),
}
WHITE = (255, 255, 255, 255)


def draw(size, colour, edge, *, maskable=False, rounded=True, transparent=False):
    """The mark on a square. Maskable icons keep the cross inside the middle 60%."""
    scale = 4
    big = size * scale
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    paint = ImageDraw.Draw(image)
    if not transparent:
        radius = 0 if (maskable or not rounded) else int(big * 0.22)
        paint.rounded_rectangle([0, 0, big - 1, big - 1], radius=radius, fill=colour + (255,))
        # A darker lower half, so the tile has some depth on a white home screen.
        shade = Image.new("RGBA", (big, big), edge + (255,))
        fade = Image.linear_gradient("L").resize((big, big))
        mask = Image.new("L", (big, big), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, big - 1, big - 1], radius=radius, fill=255)
        image.paste(shade, (0, 0), Image.composite(fade, mask.point(lambda v: 0), mask))
    arm = big * (0.17 if maskable else 0.2)
    reach = big * (0.27 if maskable else 0.33)
    middle = big / 2
    corner = arm * 0.28
    paint.rounded_rectangle(
        [middle - arm / 2, middle - reach, middle + arm / 2, middle + reach], corner, WHITE
    )
    paint.rounded_rectangle(
        [middle - reach, middle - arm / 2, middle + reach, middle + arm / 2], corner, WHITE
    )
    return image.resize((size, size), Image.LANCZOS)


def web():
    out = ROOT / "static" / "icons"
    out.mkdir(parents=True, exist_ok=True)
    for name, (colour, edge) in APPS.items():
        draw(192, colour, edge).save(out / f"{name}-192.png")
        draw(512, colour, edge).save(out / f"{name}-512.png")
        draw(512, colour, edge, maskable=True).save(out / f"{name}-maskable-512.png")
        # iOS rounds the corners itself and shows black behind transparency.
        draw(180, colour, edge, rounded=False).save(out / f"{name}-apple-180.png")
        draw(32, colour, edge).save(out / f"{name}-32.png")


ANDROID = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}


def android(name, colour, edge):
    res = ROOT / "clients" / "mobile" / name / "android" / "app" / "src" / "main" / "res"
    if not res.exists():
        return
    for density, size in ANDROID.items():
        folder = res / f"mipmap-{density}"
        folder.mkdir(exist_ok=True)
        draw(size, colour, edge).save(folder / "ic_launcher.png")
        round_icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        mask = Image.new("L", (size * 4, size * 4), 0)
        ImageDraw.Draw(mask).ellipse([0, 0, size * 4 - 1, size * 4 - 1], fill=255)
        round_icon.paste(
            draw(size, colour, edge, rounded=False), (0, 0), mask.resize((size, size), Image.LANCZOS)
        )
        round_icon.save(folder / "ic_launcher_round.png")
        # Adaptive icon foreground: 108dp canvas, the cross inside the middle 66dp.
        fg = int(size * 108 / 48)
        draw(fg, colour, edge, maskable=True, transparent=True).save(folder / "ic_launcher_foreground.png")
    values = res / "values"
    values.mkdir(exist_ok=True)
    hex_colour = "".join(f"{part:02x}" for part in colour)
    (values / "ic_launcher_background.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
        f'    <color name="ic_launcher_background">#{hex_colour}</color>\n</resources>\n',
        encoding="utf-8",
    )
    # The splash: the mark in the middle of the app's colour.
    for folder in res.glob("drawable*"):
        splash = folder / "splash.png"
        if splash.exists():
            width, height = Image.open(splash).size
            canvas = Image.new("RGBA", (width, height), colour + (255,))
            mark = draw(min(width, height) // 3, colour, edge, transparent=True)
            canvas.paste(mark, ((width - mark.width) // 2, (height - mark.height) // 2), mark)
            canvas.convert("RGB").save(splash)


def ios(name, colour, edge):
    assets = ROOT / "clients" / "mobile" / name / "ios" / "App" / "App" / "Assets.xcassets"
    icon = assets / "AppIcon.appiconset"
    if icon.exists():
        for png in icon.glob("*.png"):
            size = Image.open(png).size[0]
            draw(size, colour, edge, rounded=False).convert("RGB").save(png)
    splash = assets / "Splash.imageset"
    if splash.exists():
        for png in splash.glob("*.png"):
            width, height = Image.open(png).size
            canvas = Image.new("RGBA", (width, height), colour + (255,))
            mark = draw(min(width, height) // 4, colour, edge, transparent=True)
            canvas.paste(mark, ((width - mark.width) // 2, (height - mark.height) // 2), mark)
            canvas.convert("RGB").save(png)


def desktop():
    build = ROOT / "clients" / "desktop" / "build"
    if not build.parent.exists():
        return
    build.mkdir(exist_ok=True)
    colour, edge = APPS["staff"]
    big = draw(1024, colour, edge)
    big.save(build / "icon.png")
    big.save(
        build / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    )


if __name__ == "__main__":
    web()
    for app, (colour, edge) in APPS.items():
        android(app, colour, edge)
        ios(app, colour, edge)
    desktop()
    print("Icons drawn.")
