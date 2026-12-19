"""Template hygiene checks.

Cheap, and they catch the kind of mistake that only shows up as rubbish on a user's
screen rather than as an exception.
"""

import re
from pathlib import Path

from django.conf import settings
from django.template.loader import get_template
from django.urls import reverse

import pytest

TEMPLATE_DIR = Path(settings.BASE_DIR) / "templates"


def template_files():
    return sorted(TEMPLATE_DIR.rglob("*.html"))


def test_there_are_templates_to_check():
    assert template_files(), "no templates found -- these guards would pass vacuously"


@pytest.mark.parametrize("path", template_files(), ids=lambda p: p.name)
def test_every_template_compiles(path):
    """A syntax error in a template is otherwise only found by visiting the page."""
    get_template(str(path.relative_to(TEMPLATE_DIR)).replace("\\", "/"))


@pytest.mark.parametrize("path", template_files(), ids=lambda p: p.name)
def test_no_multiline_hash_comments(path):
    """`{# ... #}` is single-line only; spanning lines renders the comment to the page."""
    text = path.read_text(encoding="utf-8")
    for match in re.finditer(r"\{#", text):
        rest = text[match.start() :]
        line_end = rest.find("\n")
        close = rest.find("#}")
        assert close != -1 and (line_end == -1 or close < line_end), (
            f"{path.name}: a {{# #}} comment spans lines and will be printed to the page. "
            f"Use {{% comment %}}...{{% endcomment %}} instead."
        )


@pytest.mark.parametrize("path", template_files(), ids=lambda p: p.name)
def test_no_literal_hex_colours_in_templates(path):
    """Colours belong to the palette, not to markup.

    The one exception is the branding preview, which deliberately paints sample swatches
    from the *token values being edited* -- it reads them from `tokens.*`, never literals.
    """
    text = path.read_text(encoding="utf-8")
    literals = re.findall(r"#[0-9a-fA-F]{6}\b", text)
    assert not literals, (
        f"{path.name} contains literal colour(s) {set(literals)}. Use a theme token "
        f"(var(--primary) and friends) so the hospital's palette drives it."
    )


def test_every_class_a_template_uses_has_a_rule():
    """Catches a shell that was styled under a different name.

    The platform console was written against `.sidebar` and `.topbar` while the
    stylesheet defines `.app-sidebar` and `.app-topbar`. Everything rendered, nothing
    errored, and the console's navigation came out as pale grey text on a white panel.
    No Python test could see it; this one can.
    """
    css = ""
    for sheet in (Path(settings.BASE_DIR) / "static" / "css").glob("*.css"):
        css += sheet.read_text(encoding="utf-8")
    defined = set(re.findall(r"\.([a-zA-Z][\w-]*)", css))

    # Bootstrap and Bootstrap Icons (`bi bi-...`) supply their own; only our vocabulary
    # is in question here.
    bootstrap = re.compile(
        r"^(col|row|container|d|btn|badge|form|input|table|nav|navbar|card|modal|dropdown|"
        r"alert|text|bg|border|m[tbxyse]?|p[tbxyse]?|g|w|h|align|justify|flex|"
        r"float|fw|fs|small|lead|img|list|close|collapse|offcanvas|spinner|visually|"
        r"position|top|end|start|bottom|rounded|shadow|overflow|order|gap|ms|me|mx|my|"
        r"ps|pe|px|py|is|has|ratio|accordion|progress|placeholder|link|opacity|user|z|"
        r"vstack|hstack|sr|bi)([-_]|$)"
    )

    unstyled = {}
    for template in template_files():
        # Scripts build class strings by concatenation, so scanning them yields
        # fragments of JavaScript rather than class names.
        html = re.sub(r"<script\b.*?</script>", "", template.read_text(encoding="utf-8"), flags=re.S)
        for attribute in re.findall(r'class="([^"{}]*)"', html):
            for name in attribute.split():
                if name not in defined and not bootstrap.match(name):
                    unstyled.setdefault(name, set()).add(template.name)

    assert not unstyled, "these classes are used in templates but no stylesheet defines them: " + ", ".join(
        f"{name} ({', '.join(sorted(files))})" for name, files in sorted(unstyled.items())
    )


@pytest.mark.django_db
def test_every_css_variable_used_reaches_the_page(client):
    """A `var(--typo)` is silent: the property just does nothing.

    Read from a real page -- its inline theme block and the stylesheets it links --
    not from whatever is in the css folder. An earlier version counted a file that
    no page loaded, so it passed while every rounded corner in the application was
    missing and every printed sheet came out dark.
    """
    page = client.get(reverse("accounts:login")).content.decode()
    linked = re.findall(r'href="/?static/(css/[^"?]+\.css)', page)
    assert linked, "the page links none of our stylesheets"
    css = "".join((Path(settings.BASE_DIR) / "static" / name).read_text(encoding="utf-8") for name in linked)
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    inline = "".join(re.findall(r"<style[^>]*>(.*?)</style>", page, flags=re.S))

    used = set(re.findall(r"var\(\s*(--[a-z0-9-]+)", css))
    defined = set(re.findall(r"(--[a-z0-9-]+)\s*:", css + inline))
    assert not used - defined, (
        f"Used but never defined on the page: {sorted(used - defined)}. Define them in the "
        ":root of static/css/app.css, or in theme_root_style if a hospital should choose them."
    )


def test_no_stylesheet_is_left_unlinked():
    base = (TEMPLATE_DIR / "base.html").read_text(encoding="utf-8")
    for sheet in (Path(settings.BASE_DIR) / "static" / "css").glob("*.css"):
        assert f"css/{sheet.name}" in base, f"{sheet.name} exists but no page loads it"


def test_no_block_is_defined_inside_an_included_template():
    """A `{% block %}` in an included file can never be overridden.

    Django resolves blocks through `{% extends %}`, not through `{% include %}`: an
    include renders as its own little template, so a block it defines belongs to it
    and the page that "overrides" it is ignored without a word. The page head used
    to live in an include, which meant every `{% block page_actions %}` in the
    project -- Add, Export, Book, Register -- rendered nothing at all, on every
    screen, for as long as it had existed. No test caught it because no test asked
    whether a button was on the page; walking the site did, in about a minute.
    """
    root = Path(settings.BASE_DIR) / "templates"
    offenders = {}
    included = set()
    include_pattern = re.compile(r"{%\s*include\s+[\"']([^\"']+)[\"']")
    block_pattern = re.compile(r"{%\s*block\s+(\w+)")

    for path in root.rglob("*.html"):
        for name in include_pattern.findall(path.read_text(encoding="utf-8")):
            included.add(name)

    for name in sorted(included):
        path = root / name
        if not path.exists():
            continue
        blocks = block_pattern.findall(path.read_text(encoding="utf-8"))
        if blocks:
            offenders[name] = blocks

    assert not offenders, (
        "these templates are included but define blocks, which can never be "
        f"overridden: {offenders}. Inline the markup in the base template instead."
    )


def test_the_page_head_offers_an_overridable_actions_block():
    """The regression test for the bug above, from the other direction."""
    for name in ("dashboard/base.html", "platform/base.html"):
        body = (Path(settings.BASE_DIR) / "templates" / name).read_text(encoding="utf-8")
        assert "{% block page_actions %}" in body, f"{name} lost its page_actions block"


def test_messages_are_not_hidden_by_bootstrap():
    """Bootstrap ships `.toast:not(.show) { display: none }`, and we never add `.show`.

    For twelve phases every "Saved" and every refusal was rendered into the page and
    shown to nobody. Tests that look for the words in the HTML all passed.
    """
    css = (Path(settings.BASE_DIR) / "static" / "css" / "app.css").read_text(encoding="utf-8")
    rule = re.search(r"\.toast-stack \.toast\s*\{([^}]*)\}", css)
    assert rule and "display: block" in rule.group(1)
