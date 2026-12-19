"""Loading DGDA's register into the catalogue, and a hospital adopting entries from it.

Ported from MediPOS's catalogue (`apps/catalog/services.py` there), which reads DGDA's own
export as it comes: Company, Trade Name, Generic Name With Strength, Dosage Form, DAR No.
"""

import csv
import gzip
import io
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.utils.translation import gettext as _

from apps.masters.models import DoseForm, Medicine

from .models import CatalogMedicine, search_text

BATCH = 1000

#: Our names for a column, then the names other lists use for it.
ALIASES = {
    "brand_name": ["brand name", "brand", "trade name", "name", "medicine name"],
    "generic_name": ["generic", "generic name", "molecule", "composition"],
    "strength": ["strength"],
    "generic_strength": [
        "generic name with strength",
        "generice name with strength",
        "generic with strength",
    ],
    "dose_form": ["dosage form", "form", "dosage"],
    "manufacturer": ["manufacturer", "company", "manufacturer name"],
    "pack_size": ["pack size", "pack", "packing"],
    "unit_price": ["unit price", "price", "mrp", "unit price (tk)"],
    "dar_number": ["dar no", "dar", "dar number", "dar no.", "registration no", "reg no"],
}

#: DGDA also registers what factories buy by the kilo or litre. No pharmacy sells it.
NOT_FOR_PHARMACIES = {"raw materials", "raw material", "kg", "liter", "litre"}

#: DGDA's 150-odd form names, read in this order: the first word found decides.
#: "Inhalation Capsule" is an inhaler, not a capsule; "Eye Drops" are drops.
FORM_WORDS = [
    (("inhal", "aerosol", "nebuli", "respi", "resperi"), DoseForm.INHALER),
    (("infusion", "dialysis", "irrigation", "pvc bag", "blood bag"), DoseForm.INFUSION),
    (("inject", "vaccine", "syringe"), DoseForm.INJECTION),
    (("drop",), DoseForm.DROPS),
    (("suppositor", "per rectal"), DoseForm.SUPPOSITORY),
    (
        ("sachet", "sached", "granule", "oral powder", "oral saline", "water soluble", "powder for oral"),
        DoseForm.SACHET,
    ),
    (("suspension", "pellets", "emulsion"), DoseForm.SUSPENSION),
    (("syrup", "linctus", "elixir", "oral solution", "oral liquid", "liquid"), DoseForm.SYRUP),
    (("cream", "ointment", "gel", "lotion", "paste"), DoseForm.CREAM),
    (("capsule", "cozycap"), DoseForm.CAPSULE),
    (("tablet", "bolus"), DoseForm.TABLET),
]

# "Isoniazid + Rifampicin 75 mg + 150 mg": the generics, then one strength for each.
_UNITS = (
    r"mg|mcg|µg|ug|gm|g|kg|ng|ml|mL|l|L|litre|liter|IU|iu|I\.U\.|unit|units|Unit|Units|USP\s*Units?|"
    r"lac|Lac|lakh|Lakh|million|Million|billion|Billion|MIU|mmol|mEq|meq|ppm|cfu|CFU|spores|Spores|"
    r"w/w|w/v|v/v|v/w|mm|cm|mOsm|kcal|Kcal|dose|Dose"
)
_NUM = r"(?:\d+(?:[.,]\d+)*|[.,]\d+)"
_UNIT_WORDS = rf"(?:(?:{_UNITS})\b|%)(?:\s+(?:{_UNITS})\b)*"
_PER = rf"(?:\s*/\s*(?:{_NUM}\s*)?[A-Za-zµ%][\w%.]*(?:\s+[A-Za-z]+)?)?"
_ITEM = rf"{_NUM}\s*{_UNIT_WORDS}{_PER}"
_STRENGTH = re.compile(rf"^{_ITEM}(?:\s*\+\s*{_ITEM})*$")
_STRENGTH_START = re.compile(rf"\s(?={_NUM}\s*{_UNIT_WORDS})")


def dose_form(registered):
    """Our form for DGDA's name for one. Anything not recognised is Other."""
    text = (registered or "").lower()
    for words, form in FORM_WORDS:
        if any(word in text for word in words):
            return form
    return DoseForm.OTHER


def split_generic_strength(text):
    """("Meropenem", "1 gm/vial") from "Meropenem 1 gm/vial".

    The strength starts at the first number from which the rest reads as strengths, so a
    name with a number in it stays whole ("Polyethylene Glycol 3350 17 gm").
    """
    text = " ".join((text or "").split())
    for match in _STRENGTH_START.finditer(text):
        rest = text[match.end() :]
        if _STRENGTH.match(rest):
            return text[: match.start()].strip(), re.sub(r"(?<!\d)([.,]\d)", r"0\1", rest)
    return text, ""


def shorten(text, limit):
    """Cut a long generic or strength to fit, at a " + " or a space, with an ellipsis."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    for mark in (" + ", " "):
        at = cut.rfind(mark)
        if at > limit // 2:
            cut = cut[:at]
            break
    return cut.rstrip(" +,") + "…"


def squash(value, limit):
    return " ".join(str(value or "").split())[:limit]


def _price(text):
    text = (text or "").replace("৳", "").replace(",", "").strip()
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(_("“%(price)s” is not a price.") % {"price": text}) from exc
    return value if value >= 0 else None


@dataclass
class ImportResult:
    created: int = 0
    updated: int = 0
    duplicates: int = 0  # the same brand, strength, form and maker again
    not_for_pharmacies: int = 0  # raw materials sold by the kilo or litre
    errors: list = field(default_factory=list)  # (row number, what is wrong)


def read_rows(data, name):
    """Rows of a .csv or .csv.gz file, as lists, the header line first."""
    if name.endswith(".gz"):
        data = gzip.decompress(data)
    text = data.decode("utf-8-sig", errors="replace")
    return list(csv.reader(io.StringIO(text)))


def _columns(header):
    found = {}
    names = [" ".join((cell or "").lower().replace("_", " ").split()) for cell in header]
    for key, aliases in ALIASES.items():
        for alias in aliases:
            if alias in names:
                found[key] = names.index(alias)
                break
    return found


@transaction.atomic
def import_catalog(rows):
    """Add new catalogue rows and refresh those already there (same brand, strength, form, maker).

    `rows` is a list of lists, the first one the header. A newer DGDA export can be loaded
    over an older one: what it still lists is refreshed, and nothing is deleted.
    """
    result = ImportResult()
    if not rows:
        result.errors.append((1, _("The file is empty.")))
        return result
    columns = _columns(rows[0])
    if "brand_name" not in columns:
        result.errors.append((1, _("No brand name (or Trade Name) column.")))
        return result

    def cell(values, key):
        index = columns.get(key)
        return "" if index is None or index >= len(values) else (values[index] or "").strip()

    def key_of(row):
        return (row.brand_name, row.strength, row.form_as_registered, row.manufacturer)

    existing = {key_of(row): row for row in CatalogMedicine.objects.all()}
    new, changed, seen = [], {}, set()
    for number, values in enumerate(rows[1:], start=2):
        brand = squash(cell(values, "brand_name"), 150)
        if not brand:
            result.errors.append((number, _("the brand name is missing")))
            continue
        registered = squash(cell(values, "dose_form"), 60)
        if registered.lower() in NOT_FOR_PHARMACIES:
            result.not_for_pharmacies += 1
            continue
        try:
            price = _price(cell(values, "unit_price"))
        except ValueError as exc:
            result.errors.append((number, str(exc)))
            continue
        generic, strength = cell(values, "generic_name"), cell(values, "strength")
        if not generic and not strength:
            generic, strength = split_generic_strength(cell(values, "generic_strength"))
        row = CatalogMedicine(
            brand_name=brand,
            strength=squash(strength, 300),
            form_as_registered=registered,
            dose_form=dose_form(registered),
            manufacturer=squash(cell(values, "manufacturer"), 150),
            generic_name=squash(generic, 500),
            pack_size=squash(cell(values, "pack_size"), 60),
            unit_price=price,
            dar_number=squash(cell(values, "dar_number"), 30),
        )
        key = key_of(row)
        if key in seen:
            result.duplicates += 1
            continue
        seen.add(key)
        row.search_text = search_text(
            row.brand_name, row.strength, row.generic_name, row.manufacturer, row.dar_number
        )
        if key in existing:
            old = existing[key]
            for name in ("generic_name", "dose_form", "pack_size", "unit_price", "dar_number", "search_text"):
                setattr(old, name, getattr(row, name))
            old.is_active = True
            changed[old.pk] = old
        else:
            new.append(row)
    CatalogMedicine.objects.bulk_create(new, batch_size=BATCH)
    CatalogMedicine.objects.bulk_update(
        list(changed.values()),
        ["generic_name", "dose_form", "pack_size", "unit_price", "dar_number", "search_text", "is_active"],
        batch_size=BATCH,
    )
    result.created, result.updated = len(new), len(changed)
    return result


def search(queryset, term):
    """Every word somewhere in brand, strength, generic, maker or DAR number."""
    for word in (term or "").lower().split():
        queryset = queryset.filter(search_text__contains=word)
    return queryset


def adopted_ids():
    """Catalogue entries the current hospital already has in its own list."""
    return set(Medicine.objects.exclude(catalog_ref=None).values_list("catalog_ref_id", flat=True))


def adopt(entries):
    """Copy catalogue entries into the current hospital's medicine list.

    Returns (added, already there). Runs inside the hospital's tenant context. An entry the
    hospital already typed in by hand (same brand, strength and form) is linked to the
    catalogue rather than added twice.
    """
    have = adopted_ids()
    added = 0
    for entry in entries:
        if entry.pk in have:
            continue
        strength = shorten(entry.strength, 60)
        own = Medicine.objects.filter(
            brand_name=entry.brand_name[:120], strength=strength, dose_form=entry.dose_form
        ).first()
        if own is not None:
            if own.catalog_ref_id is None:
                own.catalog_ref = entry
                own.save(update_fields=["catalog_ref"])
            continue
        try:
            with transaction.atomic():
                Medicine.objects.create(
                    brand_name=entry.brand_name[:120],
                    generic_name=shorten(entry.generic_name, 160) or entry.brand_name[:160],
                    strength=strength,
                    dose_form=entry.dose_form,
                    manufacturer=shorten(entry.manufacturer, 120),
                    mrp=entry.unit_price,
                    catalog_ref=entry,
                )
        except IntegrityError:  # two catalogue rows that shorten to the same medicine
            continue
        added += 1
    return added, len(entries) - added
