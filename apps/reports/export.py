"""A sheet as a file."""

import csv
import io
from datetime import date
from decimal import Decimal

from django.utils.encoding import force_str

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from .kit import DAY, MONEY, PERCENT

TYPES = {
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
#: What a spreadsheet takes as the start of a sum. A patient can be registered under any name.
SUMS = ("=", "+", "-", "@", "\t", "\r")


def _plain(value):
    if value is None:
        return ""
    return value if isinstance(value, int | float | Decimal | date) else force_str(value)


def _table(sheet):
    yield [force_str(column.label) for column in sheet.columns]
    for row in sheet.rows:
        yield [_plain(value) for _column, value in sheet.cells(row)]
    if sheet.total:
        cells = [_plain(value) for _column, value in sheet.cells(sheet.total)]
        if cells[0] == "":
            cells[0] = "Total"
        yield cells


def as_csv(sheet):
    out = io.StringIO()
    writer = csv.writer(out)
    for cells in _table(sheet):
        writer.writerow(
            [f"'{cell}" if isinstance(cell, str) and cell.startswith(SUMS) else cell for cell in cells]
        )
    # The mark at the front is how Excel knows a CSV is not in the local code page.
    return ("﻿" + out.getvalue()).encode("utf-8")


def as_xlsx(sheet, title, lines=()):
    """`lines` go above the table: the hospital, the dates, what it was narrowed to."""
    book = Workbook()
    page = book.active
    page.title = "Report"

    at = 0

    def write(cells, bold=False):
        nonlocal at
        at += 1
        for index, value in enumerate(cells, start=1):
            cell = page.cell(row=at, column=index, value=value)
            if isinstance(value, str):
                cell.data_type = "s"  # as text, whatever it starts with
            if bold:
                cell.font = Font(bold=True)

    write([force_str(title)], bold=True)
    for line in lines:
        write([force_str(line)])
    at += 1
    table = list(_table(sheet))
    first = at + 1
    for number, cells in enumerate(table):
        write(cells, bold=number == 0 or (bool(sheet.total) and number == len(table) - 1))
    formats = {MONEY: "#,##0.00", PERCENT: "0.0", DAY: "d mmm yyyy"}
    for index, column in enumerate(sheet.columns, start=1):
        width = max((len(force_str(cells[index - 1])) for cells in table), default=10)
        page.column_dimensions[get_column_letter(index)].width = min(max(width + 2, 10), 50)
        if column.kind in formats:
            for row in range(first + 1, at + 1):
                page.cell(row=row, column=index).number_format = formats[column.kind]
    page.freeze_panes = page.cell(row=first + 1, column=1)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def make(kind, sheet, title, lines=()):
    return as_xlsx(sheet, title, lines) if kind == "xlsx" else as_csv(sheet)
