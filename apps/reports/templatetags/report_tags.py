from decimal import Decimal

from django import template
from django.utils.formats import date_format, number_format

from apps.reports.kit import DAY, MONEY, NUMBER, PERCENT

register = template.Library()


@register.simple_tag
def cell(column, value):
    """One figure, written the way its column is read."""
    if value is None or value == "":
        return ""
    if column.kind == MONEY:
        return number_format(value, 2, force_grouping=True)
    if column.kind == PERCENT:
        return f"{value}%"
    if column.kind == DAY:
        return date_format(value, "D, j M Y")
    if column.kind == NUMBER:
        value = Decimal(value)
        return number_format(value.normalize() if value % 1 else int(value), force_grouping=True)
    return value


@register.filter
def cash(value):
    return number_format(value or 0, 2, force_grouping=True)
