"""The stretch of time a report covers."""

from dataclasses import dataclass
from datetime import date, timedelta

from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.formats import date_format
from django.utils.translation import gettext_lazy as _

#: Long enough for a year against a leap year, short enough that nobody asks for a decade.
LONGEST_DAYS = 366

PRESETS = [
    ("today", _("Today")),
    ("yesterday", _("Yesterday")),
    ("week", _("Last 7 days")),
    ("month", _("This month")),
    ("last_month", _("Last month")),
    ("30_days", _("Last 30 days")),
    ("quarter", _("Last 3 months")),
    ("year", _("This year")),
    ("custom", _("Choose dates")),
]
DEFAULT = "month"


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    preset: str = "custom"

    @property
    def days(self):
        return [self.start + timedelta(days=n) for n in range((self.end - self.start).days + 1)]

    @property
    def label(self):
        if self.start == self.end:
            return date_format(self.start, "j M Y")
        return f"{date_format(self.start, 'j M Y')} - {date_format(self.end, 'j M Y')}"


def last_month(today):
    end = today.replace(day=1) - timedelta(days=1)
    return end.replace(day=1), end


def resolve(preset, start=None, end=None, today=None):
    """A period from what was asked for. Nonsense falls back to this month."""
    today = today or timezone.localdate()
    days = {
        "today": (today, today),
        "yesterday": (today - timedelta(days=1),) * 2,
        "week": (today - timedelta(days=6), today),
        "month": (today.replace(day=1), today),
        "last_month": last_month(today),
        "30_days": (today - timedelta(days=29), today),
        "quarter": (today - timedelta(days=90), today),
        "year": (today.replace(month=1, day=1), today),
    }
    if preset in days:
        return Period(*days[preset], preset)
    start, end = _day(start), _day(end)
    if preset != "custom" or not (start or end):
        return Period(*days[DEFAULT], DEFAULT)
    start, end = start or end, end or start
    if end < start:
        start, end = end, start
    return Period(max(start, end - timedelta(days=LONGEST_DAYS - 1)), end)


def _day(value):
    if isinstance(value, date):
        return value
    try:
        return parse_date(value or "")
    except ValueError:
        return None
