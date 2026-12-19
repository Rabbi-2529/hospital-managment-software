"""Messages to patients, and notices to staff.

A message is a row before it is anything else. It is written with the work it is about, and
sent afterwards by something that can wait for a slow gateway and try again. Whatever happens,
the row is there to answer the only question anybody asks later: were they told?
"""

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.crypto import EncryptedCharField
from apps.core.models import TenantManager, TenantOwnedModel, TenantQuerySet
from apps.core.numbered import user_key

from .wording import EVENTS, sms_parts, unknown_words


class Channel(models.TextChoices):
    SMS = "sms", _("SMS")
    WHATSAPP = "whatsapp", _("WhatsApp")
    EMAIL = "email", _("Email")


class MessageTemplate(TenantOwnedModel):
    """This hospital's own words for one message on one channel.

    Only what has been changed is kept. Everything else comes from `wording.EVENTS`.
    """

    event = models.CharField(max_length=24, choices=[(key, event.label) for key, event in EVENTS.items()])
    channel = models.CharField(max_length=8, choices=Channel.choices)
    subject = models.CharField(_("subject"), max_length=150, blank=True, help_text=_("For email."))
    body = models.TextField(_("message"), max_length=1500)
    is_active = models.BooleanField(_("send it"), default=True)
    changed_by = user_key()

    class Meta:
        verbose_name = _("message wording")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "event", "channel"], name="uniq_wording_per_channel")
        ]

    def __str__(self):
        return f"{self.get_event_display()} ({self.get_channel_display()})"

    def clean(self):
        wrong = {}
        for name in ("subject", "body"):
            if words := unknown_words(self.event, getattr(self, name)):
                wrong[name] = _("There is nothing to put in place of %(words)s.") % {
                    "words": ", ".join(f"{{{word}}}" for word in words)
                }
        if self.event == "portal_code" and "{code}" not in self.body:
            wrong["body"] = _("Without {code} nobody can use it.")
        if wrong:
            raise ValidationError(wrong)

    @property
    def parts(self):
        return sms_parts(self.body)


class Provider(models.TextChoices):
    SMTP = "smtp", _("A mail server (SMTP)")
    WEB = "web", _("An SMS company's web address")
    TWILIO = "twilio", _("Twilio")


class Gateway(TenantOwnedModel):
    """How this hospital sends on one channel. The account is the hospital's own."""

    channel = models.CharField(max_length=8, choices=Channel.choices, editable=False)
    provider = models.CharField(_("sent through"), max_length=8, choices=Provider.choices)
    sender = models.CharField(
        _("sender"),
        max_length=120,
        blank=True,
        help_text=_("The name or number it comes from, or the address for email."),
    )
    host = models.CharField(_("mail server"), max_length=200, blank=True)
    port = models.PositiveIntegerField(_("port"), null=True, blank=True)
    account = models.CharField(_("user name or account"), max_length=200, blank=True)
    secret = EncryptedCharField(_("password or key"), max_length=300, blank=True)
    url = models.URLField(_("web address"), max_length=300, blank=True)
    fields = models.TextField(
        _("what to send"),
        blank=True,
        help_text=_(
            "One name=value on each line, as the company's instructions give them. Use {to}, {text}, "
            "{sender}, {account} and {secret}."
        ),
    )
    good_answer = models.CharField(
        _("a good answer contains"),
        max_length=80,
        blank=True,
        help_text=_(
            "Many companies answer with an error and call it a success. Give a word that is only there when it worked."
        ),
    )
    country_code = models.CharField(
        _("country code"),
        max_length=4,
        default="880",
        help_text=_("Put in front of numbers written locally."),
    )
    is_active = models.BooleanField(_("active"), default=True)
    checked_at = models.DateTimeField(_("last test that worked"), null=True, blank=True, editable=False)
    changed_by = user_key()

    class Meta:
        ordering = ["channel"]
        verbose_name = _("gateway")
        constraints = [models.UniqueConstraint(fields=["tenant", "channel"], name="uniq_gateway_per_channel")]

    def __str__(self):
        return f"{self.get_channel_display()}: {self.get_provider_display()}"

    def get_absolute_url(self):
        return reverse("notifications:gateway", args=[self.channel])


class MessageState(models.TextChoices):
    QUEUED = "queued", _("Waiting to go")
    SENDING = "sending", _("Going")
    SENT = "sent", _("Sent")
    FAILED = "failed", _("Failed")
    SKIPPED = "skipped", _("Not sent")


class MessageQuerySet(TenantQuerySet):
    def due(self):
        return self.filter(state=MessageState.QUEUED, send_at__lte=timezone.now())


class Message(TenantOwnedModel):
    """One message to one person."""

    event = models.CharField(
        _("about"), max_length=24, choices=MessageTemplate._meta.get_field("event").choices
    )
    channel = models.CharField(_("by"), max_length=8, choices=Channel.choices)
    patient = models.ForeignKey(
        "patients.Patient", on_delete=models.CASCADE, null=True, blank=True, related_name="messages"
    )
    to = models.CharField(_("to"), max_length=254)
    subject = models.CharField(_("subject"), max_length=150, blank=True)
    body = models.TextField(_("message"))
    state = models.CharField(
        _("state"), max_length=8, choices=MessageState.choices, default=MessageState.QUEUED
    )
    send_at = models.DateTimeField(_("goes"), default=timezone.now, db_index=True)
    tries = models.PositiveSmallIntegerField(_("tries"), default=0)
    sent_at = models.DateTimeField(_("sent"), null=True, blank=True)
    error = models.CharField(_("what went wrong"), max_length=250, blank=True)
    reference = models.CharField(_("the gateway's number"), max_length=120, blank=True)
    #: What it was about, so the same thing is never said twice.
    key = models.CharField(max_length=80, blank=True, editable=False)

    objects = TenantManager.from_queryset(MessageQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = _("message")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "key", "channel"], condition=Q(key__gt=""), name="uniq_message_per_key"
            )
        ]
        indexes = [models.Index(fields=["tenant", "state", "send_at"])]
        permissions = [("resend_message", "Can send a message again")]

    def __str__(self):
        return f"{self.get_event_display()}: {self.to}"

    def get_absolute_url(self):
        return reverse("notifications:message", args=[self.pk])

    @property
    def state_class(self):
        return {
            MessageState.SENT: "badge-success",
            MessageState.FAILED: "badge-danger",
            MessageState.SKIPPED: "badge-muted",
        }.get(self.state, "badge-info")

    @property
    def can_go_again(self):
        """A code is worthless by the time anybody asks for it to be sent again."""
        return self.state in (MessageState.FAILED, MessageState.SKIPPED) and self.event != "portal_code"


class ContactChoice(TenantOwnedModel):
    """What a patient does not mind receiving. No row means nobody has asked them."""

    patient = models.OneToOneField(
        "patients.Patient", on_delete=models.CASCADE, related_name="contact_choice"
    )
    sms = models.BooleanField(_("SMS"), default=True)
    whatsapp = models.BooleanField(_("WhatsApp"), default=True)
    email = models.BooleanField(_("Email"), default=True)
    greetings = models.BooleanField(_("Birthday greetings"), default=True)

    class Meta:
        verbose_name = _("contact choice")

    def __str__(self):
        return str(self.patient)

    def allows(self, channel, event):
        return getattr(self, channel) and (event != "birthday" or self.greetings)


class NoticeQuerySet(TenantQuerySet):
    def unread(self):
        return self.filter(read_at__isnull=True)


class Notice(TenantOwnedModel):
    """One line behind the bell, for one member of staff."""

    user = models.ForeignKey("accounts.User", on_delete=models.CASCADE, related_name="notices")
    text = models.CharField(max_length=200)
    url = models.CharField(max_length=300, blank=True)
    is_urgent = models.BooleanField(default=False)
    read_at = models.DateTimeField(null=True, blank=True)
    key = models.CharField(max_length=80, blank=True)

    objects = TenantManager.from_queryset(NoticeQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = _("notice")
        indexes = [models.Index(fields=["tenant", "user", "read_at"])]

    def __str__(self):
        return self.text
