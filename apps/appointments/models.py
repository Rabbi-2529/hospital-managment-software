"""Phase 9 -- appointments and the OPD queue.

An appointment and a queue position are the same row at different moments, not two
records. A patient books, arrives, is given a token, waits, is called, is seen, and
leaves; modelling that as one row with a status is the only way the waiting-hall board
and the doctor's list can agree about who is next.

The token number restarts every day, per doctor, per branch. That is what the number
on the slip means to the person holding it -- "you are the eleventh patient Dr Karim
will see today" -- and a global sequence would make it meaningless.
"""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TenantManager, TenantOwnedModel, TenantQuerySet


class AppointmentStatus(models.TextChoices):
    BOOKED = "booked", _("Booked")
    CONFIRMED = "confirmed", _("Confirmed")
    CHECKED_IN = "checked_in", _("Waiting")
    CALLED = "called", _("Called")
    IN_CONSULTATION = "in_consultation", _("With the doctor")
    COMPLETED = "completed", _("Seen")
    CANCELLED = "cancelled", _("Cancelled")
    NO_SHOW = "no_show", _("Did not attend")


#: Statuses where the patient is in the building and waiting to be seen. The queue
#: board and "call next" both work from exactly this set.
WAITING_STATUSES = (AppointmentStatus.CHECKED_IN,)

#: Statuses that still occupy a slot. A cancelled appointment frees its slot for
#: someone else; a no-show does not, because the slot was held and the time is gone.
OCCUPYING_STATUSES = (
    AppointmentStatus.BOOKED,
    AppointmentStatus.CONFIRMED,
    AppointmentStatus.CHECKED_IN,
    AppointmentStatus.CALLED,
    AppointmentStatus.IN_CONSULTATION,
    AppointmentStatus.COMPLETED,
    AppointmentStatus.NO_SHOW,
)

#: Nothing more will happen to these.
CLOSED_STATUSES = (
    AppointmentStatus.COMPLETED,
    AppointmentStatus.CANCELLED,
    AppointmentStatus.NO_SHOW,
)


class AppointmentSource(models.TextChoices):
    COUNTER = "counter", _("At the counter")
    PHONE = "phone", _("By phone")
    ONLINE = "online", _("Online")
    API = "api", _("Another system")
    FOLLOWUP = "followup", _("Follow-up booked by the doctor")
    WALK_IN = "walk_in", _("Walk-in")


class VisitKind(models.TextChoices):
    NEW = "consultation", _("New consultation")
    FOLLOWUP = "followup", _("Follow-up")
    EMERGENCY = "emergency", _("Emergency")


class AppointmentQuerySet(TenantQuerySet):
    def on(self, day):
        return self.filter(start_at__date=day)

    def occupying(self):
        return self.filter(status__in=OCCUPYING_STATUSES)

    def waiting(self):
        return self.filter(status__in=WAITING_STATUSES)

    def open(self):
        return self.exclude(status__in=CLOSED_STATUSES)

    def upcoming(self):
        return self.open().filter(start_at__gte=timezone.now()).order_by("start_at")

    def for_queue(self, doctor=None, branch=None, day=None):
        queryset = self.on(day or timezone.localdate()).select_related("patient", "doctor__user")
        if doctor is not None:
            queryset = queryset.filter(doctor=doctor)
        if branch is not None:
            queryset = queryset.filter(branch=branch)
        return queryset.order_by("token_no", "start_at")


class Appointment(TenantOwnedModel):
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="appointments")
    doctor = models.ForeignKey("staff.Doctor", on_delete=models.PROTECT, related_name="appointments")
    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="appointments")
    department = models.ForeignKey(
        "masters.Department", on_delete=models.SET_NULL, null=True, blank=True, related_name="appointments"
    )

    start_at = models.DateTimeField(_("starts"), db_index=True)
    end_at = models.DateTimeField(_("ends"))
    status = models.CharField(
        _("status"), max_length=16, choices=AppointmentStatus.choices, default=AppointmentStatus.BOOKED
    )
    source = models.CharField(
        _("booked"), max_length=10, choices=AppointmentSource.choices, default=AppointmentSource.COUNTER
    )
    visit_kind = models.CharField(_("kind"), max_length=14, choices=VisitKind.choices, default=VisitKind.NEW)
    reason = models.CharField(_("reason for the visit"), max_length=250, blank=True)

    #: What the patient is being charged, captured when the appointment is made. The
    #: doctor's fee can change next week; what this patient was quoted must not.
    fee = models.DecimalField(_("fee"), max_digits=10, decimal_places=2, default=0)

    token_no = models.PositiveIntegerField(_("token"), null=True, blank=True)
    checked_in_at = models.DateTimeField(null=True, blank=True)
    called_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    cancel_reason = models.CharField(_("why it was cancelled"), max_length=250, blank=True)

    #: The appointment this one follows on from, so a course of visits reads as one
    #: thread rather than as unrelated rows on the same patient.
    follows = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="followups"
    )
    booked_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="booked_appointments"
    )
    note = models.TextField(_("note"), blank=True)

    objects = TenantManager.from_queryset(AppointmentQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-start_at"]
        verbose_name = _("appointment")
        indexes = [
            models.Index(fields=["tenant", "doctor", "start_at"]),
            models.Index(fields=["tenant", "branch", "status"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "doctor", "branch", "start_at", "token_no"],
                name="uniq_token_per_doctor_session",
                condition=models.Q(token_no__isnull=False),
            ),
        ]

    def __str__(self):
        return f"{self.patient.full_name} with {self.doctor.display_name} at {timezone.localtime(self.start_at):%d %b %H:%M}"

    def get_absolute_url(self):
        return reverse("appointments:detail", kwargs={"pk": self.pk})

    def clean(self):
        if self.start_at and self.end_at and self.end_at <= self.start_at:
            raise ValidationError({"end_at": _("An appointment has to end after it starts.")})

    # ------------------------------------------------------------- questions

    @property
    def is_closed(self):
        return self.status in CLOSED_STATUSES

    @property
    def is_waiting(self):
        return self.status in WAITING_STATUSES

    @property
    def day(self):
        return timezone.localtime(self.start_at).date()

    @property
    def waited_minutes(self):
        """How long the patient sat in the waiting hall, or has so far."""
        if not self.checked_in_at:
            return None
        end = self.called_at or timezone.now()
        return max(int((end - self.checked_in_at).total_seconds() // 60), 0)

    @property
    def is_late(self):
        """Still waiting, and their appointment time has passed."""
        return self.is_waiting and self.start_at < timezone.now()

    @property
    def status_class(self):
        return {
            AppointmentStatus.BOOKED: "badge-info",
            AppointmentStatus.CONFIRMED: "badge-info",
            AppointmentStatus.CHECKED_IN: "badge-warning",
            AppointmentStatus.CALLED: "badge-warning",
            AppointmentStatus.IN_CONSULTATION: "badge-success",
            AppointmentStatus.COMPLETED: "badge-success",
            AppointmentStatus.CANCELLED: "badge-muted",
            AppointmentStatus.NO_SHOW: "badge-danger",
        }.get(self.status, "badge-muted")


class Reminder(TenantOwnedModel):
    """A message queued for an appointment.

    Rows rather than fire-and-forget calls, because the first question anyone asks
    about a missed appointment is "was the patient actually told?", and only a record
    answers it. Which gateway finally sends it is a question the user has not settled
    yet, so the backend is pluggable and the default one only records.
    """

    class Channel(models.TextChoices):
        SMS = "sms", _("SMS")
        EMAIL = "email", _("Email")

    class State(models.TextChoices):
        QUEUED = "queued", _("Waiting to go")
        SENT = "sent", _("Sent")
        FAILED = "failed", _("Failed")
        SKIPPED = "skipped", _("Not needed")

    appointment = models.ForeignKey(Appointment, on_delete=models.CASCADE, related_name="reminders")
    channel = models.CharField(_("channel"), max_length=6, choices=Channel.choices)
    send_at = models.DateTimeField(_("send at"), db_index=True)
    to = models.CharField(_("sent to"), max_length=150)
    body = models.TextField(_("message"))
    state = models.CharField(_("state"), max_length=8, choices=State.choices, default=State.QUEUED)
    sent_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(_("what went wrong"), max_length=250, blank=True)

    class Meta:
        ordering = ["send_at"]
        verbose_name = _("appointment reminder")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "appointment", "channel", "send_at"], name="uniq_reminder_per_slot"
            ),
        ]

    def __str__(self):
        return f"{self.get_channel_display()} to {self.to}"

    @property
    def is_due(self):
        return self.state == self.State.QUEUED and self.send_at <= timezone.now()


class WaitingListEntry(TenantOwnedModel):
    """Someone who wants an appointment there is no room for yet.

    When a slot frees up -- and cancellations are constant -- this is the list the
    front desk works down, instead of the patient having to ring back every morning.
    """

    class State(models.TextChoices):
        WAITING = "waiting", _("Waiting")
        OFFERED = "offered", _("Offered a slot")
        BOOKED = "booked", _("Booked in")
        CLOSED = "closed", _("Closed")

    patient = models.ForeignKey("patients.Patient", on_delete=models.CASCADE, related_name="waiting_list")
    doctor = models.ForeignKey("staff.Doctor", on_delete=models.CASCADE, related_name="waiting_list")
    branch = models.ForeignKey("masters.Branch", on_delete=models.CASCADE, related_name="waiting_list")
    wanted_from = models.DateField(_("any day from"), default=timezone.localdate)
    wanted_to = models.DateField(_("up to"), null=True, blank=True)
    note = models.CharField(_("note"), max_length=200, blank=True)
    state = models.CharField(_("state"), max_length=8, choices=State.choices, default=State.WAITING)
    appointment = models.ForeignKey(
        Appointment, on_delete=models.SET_NULL, null=True, blank=True, related_name="from_waiting_list"
    )
    added_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["created_at"]
        verbose_name = _("waiting list entry")
        verbose_name_plural = _("waiting list")

    def __str__(self):
        return f"{self.patient.full_name} for {self.doctor.display_name}"

    @property
    def wants(self, day=None):
        return self.state == self.State.WAITING


def default_reminder_times(start_at):
    """When to remind someone about an appointment at `start_at`.

    A day before is the useful one; two hours before catches the people for whom
    yesterday was a different world. A moment that has already gone is dropped here,
    rather than queued and fired at once: nobody needs a "tomorrow" reminder about an
    appointment they booked this afternoon for tomorrow morning.
    """
    now = timezone.now()
    return [
        moment for moment in (start_at - timedelta(days=1), start_at - timedelta(hours=2)) if moment > now
    ]
