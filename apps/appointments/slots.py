"""The slot engine.

Slots are computed, never stored. A doctor's availability is a weekly pattern; turning
it into rows would mean a nightly job to extend them and a data migration every time
somebody changes their clinic hours. So the pattern plus the exceptions is the truth,
and this module derives the rest.

What a slot has to survive:

* **Two receptionists booking the same slot at the same moment.** Counting what is
  already booked and then inserting is a race, so the booking service does the whole
  thing inside a transaction with the day's rows locked -- see `services.book()`.
* **A doctor on leave.** Whole-day and part-day absences both remove slots.
* **A cap above one.** Busy OPDs overbook on purpose, three or four to a slot; the
  engine counts rather than assumes a slot is free or taken.
* **The past.** A slot that has already started is not bookable, and offering it makes
  the whole list untrustworthy.
"""

from dataclasses import dataclass
from datetime import timedelta

from django.utils import timezone

from apps.staff.models import Availability, Leave, slot_starts

from .models import OCCUPYING_STATUSES, Appointment


@dataclass
class Slot:
    start: object
    end: object
    capacity: int
    taken: int
    availability_id: int = None

    @property
    def free(self):
        return max(self.capacity - self.taken, 0)

    @property
    def is_open(self):
        return self.free > 0 and self.start > timezone.now()

    @property
    def is_past(self):
        return self.start <= timezone.now()

    @property
    def label(self):
        return timezone.localtime(self.start).strftime("%H:%M")

    def as_dict(self):
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "label": self.label,
            "capacity": self.capacity,
            "taken": self.taken,
            "free": self.free,
            "open": self.is_open,
        }


def sessions_on(doctor, day, branch=None):
    """The doctor's clinic sessions on one day, after their time off is applied."""
    queryset = Availability.objects.active().filter(doctor=doctor, weekday=day.weekday())
    if branch is not None:
        queryset = queryset.filter(branch=branch)
    return [a for a in queryset.select_related("doctor", "branch") if a.applies_on(day)]


def _leave_windows(doctor, day):
    """Periods on `day` the doctor is away, as (start, end) datetimes.

    A whole-day absence comes back as the whole day rather than as a special case, so
    the caller has one shape to reason about instead of two.
    """
    tz = timezone.get_current_timezone()
    day_start = timezone.make_aware(timezone.datetime.combine(day, timezone.datetime.min.time()), tz)
    windows = []
    for leave in Leave.objects.covering(day).filter(doctor=doctor):
        if leave.is_whole_day:
            windows.append((day_start, day_start + timedelta(days=1)))
        else:
            windows.append(
                (
                    timezone.make_aware(timezone.datetime.combine(day, leave.starts_at), tz),
                    timezone.make_aware(timezone.datetime.combine(day, leave.ends_at), tz),
                )
            )
    return windows


def _overlaps(start, end, windows):
    return any(start < window_end and end > window_start for window_start, window_end in windows)


def booked_counts(doctor, day, branch=None):
    """How many appointments already sit on each slot start, as {datetime: count}.

    Counts by exact start time rather than by overlap: two appointments at 17:00 share
    a slot, one at 17:00 and one at 17:15 do not, even where the consultations would
    run into each other. The slot is the unit the cap is about.
    """
    queryset = Appointment.objects.filter(doctor=doctor, status__in=OCCUPYING_STATUSES, start_at__date=day)
    if branch is not None:
        queryset = queryset.filter(branch=branch)
    counts = {}
    for start in queryset.values_list("start_at", flat=True):
        counts[start] = counts.get(start, 0) + 1
    return counts


def slots_for(doctor, day, branch=None, include_past=False, include_full=True):
    """Every slot the doctor has on `day`, each knowing how full it is."""
    counts = booked_counts(doctor, day, branch)
    away = _leave_windows(doctor, day)
    out = []

    for session in sessions_on(doctor, day, branch):
        window_start, window_end = session.window_on(day)
        length = session.effective_slot_minutes
        step = length + doctor.buffer_minutes
        capacity = session.effective_max_per_slot

        for start in slot_starts(window_start, window_end, step, length):
            end = start + timedelta(minutes=length)
            if _overlaps(start, end, away):
                continue
            slot = Slot(
                start=start,
                end=end,
                capacity=capacity,
                taken=counts.get(start, 0),
                availability_id=session.pk,
            )
            if not include_past and slot.is_past:
                continue
            if not include_full and slot.free <= 0:
                continue
            out.append(slot)

    out.sort(key=lambda s: s.start)
    return out


def find_slot(doctor, start_at, branch=None):
    """The slot beginning exactly at `start_at`, or None.

    Booking goes through this rather than trusting a posted time, so an appointment
    cannot be dropped into the middle of a lunch break by editing the form.
    """
    day = timezone.localtime(start_at).date()
    for slot in slots_for(doctor, day, branch, include_past=True):
        if slot.start == start_at:
            return slot
    return None


def next_free_slots(doctor, branch=None, days=14, limit=10, since=None):
    """The doctor's next few open slots -- what the front desk actually wants."""
    start_day = since or timezone.localdate()
    found = []
    for offset in range(days):
        for slot in slots_for(doctor, start_day + timedelta(days=offset), branch, include_full=False):
            if slot.is_open:
                found.append(slot)
                if len(found) >= limit:
                    return found
    return found


def day_summary(doctor, day, branch=None):
    """Counts for one day: what a calendar cell and a rota page both need."""
    slots = slots_for(doctor, day, branch, include_past=True)
    return {
        "day": day,
        "slots": len(slots),
        "capacity": sum(s.capacity for s in slots),
        "booked": sum(s.taken for s in slots),
        "free": sum(s.free for s in slots),
        "on_leave": bool(_leave_windows(doctor, day)) and not slots,
    }
