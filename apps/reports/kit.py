"""What a report is, and the list of all of them.

A report is one function that takes the filters and gives back a `Sheet`. The screen, the
print page, the spreadsheet and the copy that goes out by email are all drawn from that same
sheet, so no two of them can give a different figure.
"""

from dataclasses import dataclass, field
from decimal import Decimal

from django.utils.translation import gettext_lazy as _

from apps.subscriptions.features import CLINICAL

from .periods import Period

TEXT, NUMBER, MONEY, PERCENT, DAY = "text", "number", "money", "percent", "day"


@dataclass(frozen=True)
class Column:
    key: str
    label: str
    kind: str = TEXT

    @property
    def is_figure(self):
        return self.kind in (NUMBER, MONEY, PERCENT)


@dataclass
class Chart:
    """One measure. Two measures of different size never share an axis here."""

    label: str
    labels: list
    values: list
    kind: str = "line"  # or "bar", lying down, for things rather than days

    def as_json(self):
        return {
            "label": str(self.label),
            "kind": self.kind,
            "labels": [str(label) for label in self.labels],
            "values": [None if value is None else float(value) for value in self.values],
        }


@dataclass
class Sheet:
    columns: list
    rows: list
    total: dict = field(default_factory=dict)
    chart: Chart | None = None
    #: What a reader has to know before quoting a figure from it.
    note: str = ""
    #: (label, value) pairs above the table.
    headlines: list = field(default_factory=list)

    @property
    def is_empty(self):
        return not any(
            row.get(column.key) for row in self.rows for column in self.columns if column.is_figure
        )

    def cells(self, row):
        return [(column, row.get(column.key)) for column in self.columns]


@dataclass
class Filters:
    period: Period
    branch: object = None
    department: object = None
    doctor: object = None

    def here(self, path="branch"):
        """The branch as a filter on whatever field leads to it."""
        return {path: self.branch} if self.branch is not None else {}

    def within(self, field_name):
        return {f"{field_name}__date__gte": self.period.start, f"{field_name}__date__lte": self.period.end}


@dataclass(frozen=True)
class Report:
    key: str
    title: str
    group: str
    #: Holding any one of these is enough.
    permissions: tuple
    run: object
    about: str = ""
    #: Which of "department" and "doctor" it can be narrowed by. Branch always applies.
    takes: tuple = ()
    #: False for a report of how things stand now, which has no dates to choose.
    has_period: bool = True
    #: The modules it is about. A business whose plan has none of them does not see it,
    #: whatever its people may do: a medicine shop has no clinic visits to count.
    modules: tuple = ()

    def allows(self, user):
        tenant = getattr(user, "tenant", None)
        if tenant is not None and self.modules and not any(tenant.includes(key) for key in self.modules):
            return False
        return any(user.has_perm(name) for name in self.permissions)


REPORTS: dict[str, Report] = {}

ACTIVITY, MONEY_GROUP = _("Patients and activity"), _("Money")
PHARMACY, STAFF, BOOKS = _("Pharmacy"), _("Staff"), _("The books")
GROUPS = (ACTIVITY, MONEY_GROUP, PHARMACY, STAFF, BOOKS)


#: What a report is about when it does not say.
GROUP_MODULES = {
    ACTIVITY: CLINICAL,
    MONEY_GROUP: ("billing",),
    PHARMACY: ("pharmacy",),
    STAFF: ("hr",),
    BOOKS: ("accounting",),
}


def report(key, title, group, *permissions, about="", takes=(), has_period=True, modules=None):
    def keep(function):
        if key in REPORTS:
            raise ValueError(f"There are two reports called {key}.")
        needs = tuple(modules) if modules is not None else GROUP_MODULES.get(group, ())
        REPORTS[key] = Report(key, title, group, permissions, function, about, takes, has_period, needs)
        return function

    return keep


def reports_for(user):
    """[(group, [report])] this person may open."""
    found = [row for row in REPORTS.values() if row.allows(user)]
    return [(group, rows) for group in GROUPS if (rows := [row for row in found if row.group == group])]


def add_up(rows, *keys):
    return {key: sum((row.get(key) or 0 for row in rows), Decimal(0)) for key in keys}


def percent(part, whole):
    return round(Decimal(part) / Decimal(whole) * 100, 1) if whole else None
