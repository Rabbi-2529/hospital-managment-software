"""Scheduled reports: working out what is due, and posting it."""

from django.utils import timezone
from django.utils.formats import date_format
from django.utils.text import slugify
from django.utils.translation import gettext as _

from apps.core.tenancy import tenant_context
from apps.notifications.channels import SendError, send_email

from . import export
from .kit import Filters
from .models import ReportDelivery, ReportSchedule


def describe(filters, has_period=True):
    """The lines that go above the table, so a file on its own says what it is."""
    lines = [filters.period.label] if has_period else [date_format(timezone.localdate(), "j F Y")]
    lines.append(str(filters.branch or _("All branches")))
    lines += [str(thing) for thing in (filters.department, filters.doctor) if thing]
    return lines


def file_name(report, filters, kind):
    when = filters.period.end if report.has_period else timezone.localdate()
    return f"{slugify(str(report.title))}-{when:%Y-%m-%d}.{kind}"


def send(schedule, day=None):
    """One copy. What becomes of it is written down either way."""
    day = day or schedule.due_day()
    period = schedule.period_for(day)
    sent = ReportDelivery(
        tenant=schedule.tenant, schedule=schedule, covers_from=period.start, covers_to=period.end
    )
    report = schedule.definition
    people = list(schedule.people.all())
    # Asked again each time: they may have left, or moved to another job, since this was set up.
    good = [
        user
        for user in people
        if report and user.is_active and user.tenant_id == schedule.tenant_id and report.allows(user)
    ]
    sent.left_out = ", ".join(user.full_name for user in people if user not in good)
    if report is None:
        sent.error = _("There is no such report any more.")
    elif not good:
        sent.error = _("Nobody on the list may see it.")
    else:
        filters = Filters(period, schedule.branch)
        lines = describe(filters, report.has_period)
        kind = schedule.file_kind
        data = export.make(kind, report.run(filters), report.title, [schedule.tenant.name, *lines])
        name = file_name(report, filters, kind)
        went, failed = [], []
        for user in good:
            # One letter each, so nobody is shown everybody else's address.
            try:
                send_email(
                    schedule.tenant,
                    user.email,
                    f"{report.title}, {lines[0]}",
                    _("%(report)s for %(period)s, %(branch)s, is attached.")
                    % {"report": report.title, "period": lines[0], "branch": lines[1]},
                    attachments=[(name, data, export.TYPES[kind].split(";")[0])],
                )
            except SendError as exc:
                failed.append(str(exc))
            else:
                went.append(user.full_name)
        sent.sent_to = ", ".join(went)
        sent.error = (failed[0] if failed else "")[:250]
    sent.save()
    if sent.sent_to or not good:
        ReportSchedule.objects.filter(pk=schedule.pk).update(last_for=day)
    return sent


def send_due(tenant, today=None):
    """Everything due for one hospital. A report nobody could be sent is tried again next time."""
    count = failed = 0
    with tenant_context(tenant):
        for schedule in ReportSchedule.objects.filter(is_active=True).select_related("branch"):
            if schedule.is_due(today):
                sent = send(schedule, schedule.due_day(today))
                count += bool(sent.sent_to)
                failed += bool(sent.error)
    return count, failed
