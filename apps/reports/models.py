"""Reports that send themselves, and what became of each one."""

from datetime import timedelta

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TenantOwnedModel
from apps.core.numbered import user_key

from .periods import Period, last_month


class Often(models.TextChoices):
    DAILY = "daily", _("Every day")
    WEEKLY = "weekly", _("Every week")
    MONTHLY = "monthly", _("On the 1st of the month")


class FileKind(models.TextChoices):
    EXCEL = "xlsx", _("Excel")
    CSV = "csv", _("CSV")


class ReportSchedule(TenantOwnedModel):
    """One report, to some members of staff, again and again.

    Only to staff, and what each of them may see is asked again every time. Somebody who
    changes jobs stops getting the takings the same day, without anybody remembering to
    take them off a list.
    """

    report = models.CharField(_("report"), max_length=40)
    often = models.CharField(_("how often"), max_length=8, choices=Often.choices, default=Often.DAILY)
    weekday = models.PositiveSmallIntegerField(
        _("on"),
        default=6,
        choices=[
            (5, _("Saturday")),
            (6, _("Sunday")),
            (0, _("Monday")),
            (1, _("Tuesday")),
            (2, _("Wednesday")),
            (3, _("Thursday")),
            (4, _("Friday")),
        ],
        help_text=_("For a weekly report."),
    )
    branch = models.ForeignKey(
        "masters.Branch",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("branch"),
        help_text=_("Empty for all of them."),
    )
    people = models.ManyToManyField(
        "accounts.User", related_name="+", verbose_name=_("send it to"), blank=False
    )
    file_kind = models.CharField(_("as"), max_length=5, choices=FileKind.choices, default=FileKind.EXCEL)
    is_active = models.BooleanField(_("active"), default=True)
    #: The day it last went for, so running the job twice sends it once.
    last_for = models.DateField(null=True, blank=True, editable=False)
    added_by = user_key()

    class Meta:
        ordering = ["report", "often"]
        verbose_name = _("scheduled report")
        permissions = [("activity_reportschedule", "Can see reports on patients, beds and tests")]

    def __str__(self):
        return self.title

    @property
    def definition(self):
        from .kit import REPORTS

        return REPORTS.get(self.report)

    @property
    def title(self):
        return str(self.definition.title) if self.definition else self.report

    def due_day(self, today=None):
        """The latest day it should have gone out, today included."""
        today = today or timezone.localdate()
        if self.often == Often.WEEKLY:
            return today - timedelta(days=(today.weekday() - self.weekday) % 7)
        return today.replace(day=1) if self.often == Often.MONTHLY else today

    def is_due(self, today=None):
        """Not for a day before it was set up, or the first run would send a stale one."""
        day = self.due_day(today)
        started = timezone.localtime(self.created_at).date()
        return self.is_active and day >= started and (self.last_for is None or self.last_for < day)

    def period_for(self, day):
        """What the copy that goes out on `day` covers: whole days, never a part of one."""
        yesterday = day - timedelta(days=1)
        if self.often == Often.WEEKLY:
            return Period(day - timedelta(days=7), yesterday)
        return Period(*last_month(day)) if self.often == Often.MONTHLY else Period(yesterday, yesterday)


class ReportDelivery(TenantOwnedModel):
    """One copy that went out, or did not."""

    schedule = models.ForeignKey(ReportSchedule, on_delete=models.CASCADE, related_name="deliveries")
    covers_from = models.DateField()
    covers_to = models.DateField()
    sent_to = models.TextField(_("sent to"), blank=True)
    left_out = models.TextField(_("left out"), blank=True)
    error = models.CharField(_("what went wrong"), max_length=250, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("report sent")

    def __str__(self):
        return f"{self.schedule} {self.covers_to}"
