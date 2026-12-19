"""The patient's 360-degree timeline.

Visits, admissions, lab results, prescriptions and bills are Phases 9 to 17. The
timeline that shows them is Phase 7, which means it cannot import any of them.

So it is a registry. Each later phase calls `register_source()` from its own app, and
the timeline picks it up without this module ever learning what a lab order is. The
alternative -- a view that imports eight apps and grows an `if` per phase -- would
make the patient record the one file every phase has to edit.

A source that raises is skipped with a note rather than taking the page down: a broken
pharmacy module should not stop a doctor reading an allergy list.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time

from django.utils import timezone

logger = logging.getLogger(__name__)


@dataclass(order=False)
class TimelineEvent:
    when: datetime
    title: str
    kind: str = "note"
    detail: str = ""
    url: str = ""
    icon: str = "dot"
    badge: str = ""
    meta: dict = field(default_factory=dict)
    #: True when the source gave a date with no time. The page then shows no clock
    #: reading, rather than a confident "00:00" that nobody recorded.
    all_day: bool = False

    def __post_init__(self):
        # Sources hand back whatever their model holds -- a date for an admission, a
        # datetime for a result. Normalise once, here, so sorting cannot raise.
        if isinstance(self.when, datetime):
            if timezone.is_naive(self.when):
                self.when = timezone.make_aware(self.when, timezone.get_current_timezone())
        elif isinstance(self.when, date):
            self.when = timezone.make_aware(
                datetime.combine(self.when, time.min), timezone.get_current_timezone()
            )
            self.all_day = True
        else:
            raise TypeError(f"A timeline event needs a date or datetime, got {type(self.when)!r}.")


@dataclass
class TimelineSource:
    key: str
    label: str
    fetch: Callable
    permission: str = ""
    icon: str = "dot"


REGISTRY: dict[str, TimelineSource] = {}


def register_source(key, label, fetch, permission="", icon="dot"):
    """Add a kind of event to every patient's timeline.

    `fetch(patient, limit)` returns an iterable of `TimelineEvent`.
    """
    REGISTRY[key] = TimelineSource(key=key, label=label, fetch=fetch, permission=permission, icon=icon)
    return REGISTRY[key]


def available_sources(user):
    return [s for s in REGISTRY.values() if not s.permission or user.has_perm(s.permission)]


def build(patient, user, keys=None, limit_per_source=50):
    """Every event this person may see, newest first.

    Returns (events, problems) -- problems naming any source that failed, so the page
    can say so quietly instead of pretending the patient has no history.
    """
    events, problems = [], []
    for source in available_sources(user):
        if keys and source.key not in keys:
            continue
        try:
            for event in source.fetch(patient, limit_per_source) or []:
                event.meta.setdefault("source", source.key)
                event.meta.setdefault("source_label", str(source.label))
                events.append(event)
        except Exception:
            logger.exception("Timeline source %r failed for patient %s", source.key, patient.pk)
            problems.append(source.label)
    events.sort(key=lambda e: e.when, reverse=True)
    return events, problems


def group_by_day(events):
    """Events bucketed by local date, for a timeline with date headings."""
    days = {}
    for event in events:
        days.setdefault(timezone.localtime(event.when).date(), []).append(event)
    return [{"day": day, "events": rows} for day, rows in days.items()]
