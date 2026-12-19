"""Send the appointment reminders that are due.

`send_messages` runs this each minute, so nothing else has to. A reminder goes the way every
message to a patient goes: in the hospital's own words, through its own gateway, and into the
same log. Where there is no gateway the reminder says that it was not sent.

`REMINDER_BACKEND` can name another class with a `send(reminder)` method. It returns
(sent, why not), with None for sent when it is still being tried.
"""

from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand
from django.utils import timezone
from django.utils.module_loading import import_string
from django.utils.translation import gettext as _

from apps.appointments.models import Reminder
from apps.core.tenancy import tenant_context
from apps.tenants.models import Tenant


class OutboxBackend:
    """The same way as every other message. Nothing is "sent" unless something took it."""

    def send(self, reminder):
        from apps.notifications import outbox
        from apps.notifications.models import MessageState

        appointment = reminder.appointment
        if appointment.start_at <= timezone.now():
            return False, str(_("Too late: the appointment has begun."))
        message = outbox.write(
            "appointment_reminder",
            reminder.channel,
            patient=appointment.patient,
            values=outbox.appointment_values(appointment),
            to=reminder.to,
            key=f"reminder:{reminder.pk}",
        )
        if message is None:
            return False, str(_("The hospital does not send these this way."))
        if message.state == MessageState.QUEUED and message.send_at <= timezone.now():
            message = outbox.deliver(message)
        if message.state in (MessageState.QUEUED, MessageState.SENDING):
            return None, ""  # the gateway is down, and it will be tried again
        return message.state == MessageState.SENT, message.error


class ConsoleBackend:
    def send(self, reminder):
        print(f"[{reminder.channel}] to {reminder.to}: {reminder.body}")  # noqa: T201
        return True, ""


class EmailBackend:
    """Sends the email ones and nothing else."""

    def send(self, reminder):
        if reminder.channel != Reminder.Channel.EMAIL:
            return False, "Only email is set up."
        try:
            send_mail(
                subject="Your appointment",
                message=reminder.body,
                from_email=None,
                recipient_list=[reminder.to],
                fail_silently=False,
            )
        except Exception as exc:
            return False, str(exc)[:250]
        return True, ""


def get_backend():
    path = getattr(settings, "REMINDER_BACKEND", "")
    if not path:
        return OutboxBackend()
    return import_string(path)()


class Command(BaseCommand):
    help = "Send appointment reminders that are due."

    def add_arguments(self, parser):
        parser.add_argument("--slug", help="Only this hospital.")
        parser.add_argument("--limit", type=int, default=500, help="Most reminders to send in one run.")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Say what would be sent and change nothing.",
        )

    def handle(self, *args, **options):
        backend = get_backend()
        tenants = Tenant.objects.all()
        if options.get("slug"):
            tenants = tenants.filter(slug=options["slug"])

        sent = failed = 0
        for tenant in tenants:
            if tenant.is_locked:
                continue
            with tenant_context(tenant):
                due = (
                    Reminder.objects.filter(state=Reminder.State.QUEUED, send_at__lte=timezone.now())
                    .select_related(
                        "appointment__patient", "appointment__doctor__user", "appointment__branch"
                    )
                    .order_by("send_at")[: options["limit"]]
                )
                for reminder in due:
                    if options["dry_run"]:
                        self.stdout.write(f"  would send {reminder.channel} to {reminder.to}")
                        continue
                    ok, error = backend.send(reminder)
                    if ok is None:
                        continue
                    reminder.state = Reminder.State.SENT if ok else Reminder.State.FAILED
                    reminder.sent_at = timezone.now() if ok else None
                    reminder.error = error
                    reminder.save(update_fields=["state", "sent_at", "error", "updated_at"])
                    sent += ok
                    failed += not ok

        if options["dry_run"]:
            self.stdout.write(self.style.SUCCESS("Dry run: nothing was changed."))
            return
        self.stdout.write(
            self.style.SUCCESS(f"{sent} reminder(s) sent")
            + (self.style.ERROR(f", {failed} failed") if failed else "")
            + f" using {type(backend).__name__}."
        )
