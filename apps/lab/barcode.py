"""Code 128 (set B) as SVG, for tube labels.

Written out rather than pulled in as a dependency: it is one table and a checksum,
and the label is the only thing that ties a tube to a patient once it has left the
bedside, so the bars have to be a real symbology and not a picture of one.
"""

from django.utils.safestring import mark_safe

#: Widths of bar, space, bar, space, bar, space for each of the 107 symbols.
PATTERNS = (
    "212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 "
    "221312 231212 112232 122132 122231 113222 123122 123221 223211 221132 "
    "221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 "
    "212123 212321 232121 111323 131123 131321 112313 132113 132311 211313 "
    "231113 231311 112133 112331 132131 113123 113321 133121 313121 211331 "
    "231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 "
    "314111 221411 431111 111224 111422 121124 121421 141122 141221 112214 "
    "112412 122114 122411 142112 142211 241211 221114 413111 241112 134111 "
    "111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 "
    "214121 412121 111143 111341 131141 114113 114311 411113 411311 113141 "
    "114131 311141 411131 211412 211214 211232 2331112"
).split()

START_B, STOP = 104, 106
QUIET = 10  # modules of blank either side; scanners need it to find the edges


def symbols(text):
    """The symbol values for `text`: start, data, checksum, stop."""
    if not text or any(not 32 <= ord(char) <= 126 for char in text):
        raise ValueError("Code 128 B carries printable ASCII only.")
    data = [ord(char) - 32 for char in text]
    checksum = (START_B + sum(place * value for place, value in enumerate(data, 1))) % 103
    return [START_B, *data, checksum, STOP]


def svg(text, *, height=40):
    """The barcode for `text` as a standalone SVG, one unit per module."""
    x, bars = QUIET, []
    for value in symbols(text):
        for index, width in enumerate(PATTERNS[value]):
            if index % 2 == 0:
                bars.append(f'<rect x="{x}" y="0" width="{width}" height="{height}"/>')
            x += int(width)
    total = x + QUIET
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {height}" '
        f'preserveAspectRatio="none" shape-rendering="crispEdges">'
        f'<rect width="{total}" height="{height}" fill="white"/>{"".join(bars)}</svg>'
    )


def bars(text):
    """The barcode ready for a template, or nothing for a code that cannot be drawn.

    A number in Bangla has no Code 128. The words on the label still say it.
    """
    try:
        return mark_safe(svg(text))  # noqa: S308 - rectangles only, the text is not in it
    except ValueError:
        return ""
