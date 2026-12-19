"""Bulk import and export for the master lists.

A hospital arriving with four hundred services is not going to type them in. It will
have them in a spreadsheet, so each list offers a template to fill in, an importer
that reads it back, and an export in the same shape.

Two rules the importer follows, both learned the hard way by anyone who has written
one before:

* **Nothing is saved unless every row is good.** A half-finished import leaves a
  hospital guessing which rows landed, and the natural response -- uploading the file
  again -- duplicates the ones that did.
* **A spreadsheet never holds a row id.** Relations are given by code or name and
  resolved here, because the person filling it in has no idea what a primary key is.
"""

import csv
import io
from dataclasses import dataclass, field

from django.apps import apps as django_apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponse
from django.utils.text import slugify

from openpyxl import Workbook, load_workbook

MAX_ROWS = 5000


@dataclass
class ImportResult:
    created: int = 0
    updated: int = 0
    errors: list = field(default_factory=list)

    @property
    def ok(self):
        return not self.errors

    @property
    def total(self):
        return self.created + self.updated


# ----------------------------------------------------------------------- reading


def read_rows(upload):
    """Return (headers, rows) from an .xlsx or .csv upload."""
    name = (upload.name or "").lower()
    if name.endswith(".csv"):
        text = upload.read().decode("utf-8-sig", errors="replace")
        reader = csv.reader(io.StringIO(text))
        table = [row for row in reader if any((cell or "").strip() for cell in row)]
    else:
        book = load_workbook(upload, read_only=True, data_only=True)
        sheet = book.active
        table = []
        for row in sheet.iter_rows(values_only=True):
            cells = ["" if cell is None else str(cell).strip() for cell in row]
            if any(cells):
                table.append(cells)
        book.close()

    if not table:
        return [], []
    headers = [str(cell or "").strip().lower() for cell in table[0]]
    return headers, table[1:]


def _lookup(model_label, lookup_field, value, tenant):
    model = django_apps.get_model(model_label)
    queryset = model.objects.filter(tenant=tenant)
    if hasattr(queryset, "alive"):
        queryset = queryset.alive()
    value = (value or "").strip()
    if not value:
        return None
    match = queryset.filter(**{f"{lookup_field}__iexact": value}).first()
    if match is None and lookup_field != "name":
        # People type the name they can see far more often than the code.
        match = queryset.filter(name__iexact=value).first()
    return match


def import_rows(spec, upload, tenant, update_existing=True):
    """Read `upload` into `spec`'s model. All rows or none."""
    result = ImportResult()
    headers, rows = read_rows(upload)
    if not headers:
        result.errors.append((0, "That file has no rows in it."))
        return result

    wanted = spec.import_fields
    missing = [name for name in wanted if name not in headers]
    if missing:
        result.errors.append((0, f"These columns are missing: {', '.join(missing)}."))
        return result
    if len(rows) > MAX_ROWS:
        result.errors.append((0, f"That file has {len(rows)} rows; the limit is {MAX_ROWS}."))
        return result

    index = {name: headers.index(name) for name in wanted}
    model = spec.model
    field_names = {f.name for f in model._meta.get_fields()}
    has_code = "code" in field_names

    pending = []
    for line, row in enumerate(rows, start=2):
        values, problem = {}, None
        for name in wanted:
            raw = row[index[name]] if index[name] < len(row) else ""
            if name in spec.import_lookups:
                model_label, lookup_field = spec.import_lookups[name]
                related = _lookup(model_label, lookup_field, raw, tenant)
                if related is None:
                    problem = f"no {name} matches '{raw}'"
                    break
                values[name] = related
            else:
                values[name] = (raw or "").strip()
        if problem:
            result.errors.append((line, problem))
            continue

        key_field = "code" if has_code and values.get("code") else "name"
        key_value = values.get(key_field)
        if not key_value:
            result.errors.append((line, f"{key_field} is empty"))
            continue
        if has_code and key_field == "code":
            values["code"] = str(key_value).strip().upper()
            key_value = values["code"]

        existing = model.objects.filter(tenant=tenant, **{key_field: key_value}).first()
        if existing is not None and not update_existing:
            result.errors.append((line, f"'{key_value}' is already there"))
            continue

        instance = existing or model(tenant=tenant)
        for name, value in values.items():
            setattr(instance, name, value)
        try:
            instance.full_clean(exclude=[f.name for f in model._meta.fields if f.name not in values])
        except ValidationError as exc:
            for field_name, messages in exc.message_dict.items():
                result.errors.append((line, f"{field_name}: {'; '.join(messages)}"))
            continue
        pending.append((instance, existing is not None))

    if result.errors:
        # Deliberately all-or-nothing: see the note at the top of this module.
        return result

    with transaction.atomic():
        for instance, was_existing in pending:
            instance.save()
            if was_existing:
                result.updated += 1
            else:
                result.created += 1
    return result


# ----------------------------------------------------------------------- writing


def workbook_response(filename, headers, rows):
    book = Workbook()
    sheet = book.active
    sheet.title = filename[:28] or "Sheet1"
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
        for cell in sheet[sheet.max_row]:
            if cell.data_type == "f":
                # Somebody's name is never a formula, whatever it starts with.
                cell.data_type = "s"
    for column, header in enumerate(headers, start=1):
        width = max(len(str(header)) + 2, 12)
        sheet.column_dimensions[sheet.cell(row=1, column=column).column_letter].width = width
    sheet.freeze_panes = "A2"

    buffer = io.BytesIO()
    book.save(buffer)
    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
    return response


def template_response(spec):
    """An empty spreadsheet with the right columns and one example row."""
    headers = list(spec.import_fields)
    example = []
    for name in headers:
        if name in spec.import_lookups:
            example.append("code of an existing " + name)
        elif name in {"rank", "level", "max_percent", "base_price", "rate"}:
            example.append("0")
        else:
            example.append(f"example {name}")
    return workbook_response(f"{slugify(spec.plural)}-template", headers, [example])


def export_response(spec, queryset):
    """Everything currently in the list, in the shape the importer reads back."""
    headers = list(spec.import_fields) or [c.name for c in spec.columns]
    rows = []
    for obj in queryset:
        row = []
        for name in headers:
            value = getattr(obj, name, "")
            if name in spec.import_lookups and value is not None:
                _, lookup_field = spec.import_lookups[name]
                value = getattr(value, lookup_field, str(value))
            row.append("" if value is None else str(value))
        rows.append(row)
    return workbook_response(slugify(spec.plural), headers, rows)
