"""Patients signing in from home.

A portal account is not a `User`. Every staff screen asks "is this a user of this hospital,
with this permission?", and a patient has to fail the first half of that question, not only the
second. So accounts live here, with their own sign-in and their own place in the session.
"""

import uuid

from django.contrib.auth.hashers import check_password, make_password
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext_lazy as _

from apps.core.crypto import EncryptedCharField
from apps.core.models import TenantManager, TenantOwnedModel, TenantQuerySet
from apps.core.numbered import user_key


class PayBy(models.TextChoices):
    NONE = "", _("Not offered")
    SSLCOMMERZ = "sslcommerz", _("SSLCommerz")
    STRIPE = "stripe", _("Stripe")


class PortalSetting(TenantOwnedModel):
    """What this hospital lets patients do for themselves. Closed until somebody opens it."""

    is_open = models.BooleanField(_("the portal is open"), default=False)
    allow_joining = models.BooleanField(
        _("patients can make an account themselves"),
        default=True,
        help_text=_("Otherwise they need a code from the front desk."),
    )
    allow_booking = models.BooleanField(_("patients can book"), default=True)
    days_ahead = models.PositiveSmallIntegerField(
        _("how many days ahead"), default=30, validators=[MinValueValidator(1)]
    )
    most_open = models.PositiveSmallIntegerField(
        _("most appointments waiting at once"),
        default=3,
        validators=[MinValueValidator(1)],
        help_text=_("For each patient."),
    )
    cancel_hours = models.PositiveSmallIntegerField(_("hours before that they can still cancel"), default=4)
    show_critical = models.BooleanField(
        _("show reports with a critical result"),
        default=False,
        help_text=_("Otherwise they are asked to ring first, so nobody learns it from a screen, alone."),
    )
    welcome = models.TextField(_("on the front page"), blank=True, max_length=600)
    pay_by = models.CharField(_("online payment"), max_length=10, choices=PayBy.choices, blank=True)
    pay_live = models.BooleanField(
        _("take real money"), default=False, help_text=_("Off uses the company's test system.")
    )
    pay_account = models.CharField(_("store number"), max_length=120, blank=True)
    pay_secret = EncryptedCharField(_("password or secret key"), max_length=300, blank=True)
    pay_mode = models.ForeignKey(
        "masters.PaymentMode",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("show on receipts as"),
    )
    currency = models.CharField(_("currency"), max_length=3, default="BDT")
    changed_by = user_key()

    class Meta:
        verbose_name = _("portal setting")
        constraints = [models.UniqueConstraint(fields=["tenant"], name="uniq_portal_setting")]

    def __str__(self):
        return str(_("Portal settings"))

    @property
    def can_pay(self):
        return bool(self.pay_by and self.pay_secret and self.pay_mode_id)


class PortalAccount(TenantOwnedModel):
    """Somebody who can sign in: a patient, or whoever looks after one."""

    full_name = models.CharField(_("name"), max_length=150)
    #: Written the international way, figures only, so one person cannot have it twice.
    phone = models.CharField(_("phone"), max_length=20, blank=True)
    email = models.EmailField(_("email"), blank=True)
    password = models.CharField(max_length=128, editable=False)
    is_active = models.BooleanField(_("active"), default=True)
    wrong_tries = models.PositiveSmallIntegerField(default=0, editable=False)
    locked_until = models.DateTimeField(null=True, blank=True, editable=False)
    last_seen = models.DateTimeField(_("last signed in"), null=True, blank=True, editable=False)

    class Meta:
        ordering = ["full_name"]
        verbose_name = _("portal account")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "phone"], condition=Q(phone__gt=""), name="uniq_portal_phone"
            ),
            models.UniqueConstraint(
                fields=["tenant", "email"], condition=Q(email__gt=""), name="uniq_portal_email"
            ),
        ]

    def __str__(self):
        return self.full_name

    def get_absolute_url(self):
        return reverse("online:account", args=[self.pk])

    def set_password(self, raw):
        self.password = make_password(raw)

    def check_password(self, raw):
        return check_password(raw, self.password)

    @property
    def is_locked(self):
        return bool(self.locked_until and self.locked_until > timezone.now())

    @property
    def session_hash(self):
        """Changes with the password, so changing it signs every other device out."""
        return salted_hmac("apps.portal.session", self.password, algorithm="sha256").hexdigest()

    def owns(self, session_hash):
        return constant_time_compare(self.session_hash, session_hash or "")


class Relation(models.TextChoices):
    SELF = "self", _("Themselves")
    CHILD = "child", _("Their child")
    PARENT = "parent", _("Their parent")
    SPOUSE = "spouse", _("Their husband or wife")
    OTHER = "other", _("Somebody they look after")


class LinkQuerySet(TenantQuerySet):
    def standing(self):
        return self.filter(
            Q(until__isnull=True) | Q(until__gt=timezone.localdate()),
            patient__is_deleted=False,
            patient__is_merged=False,
        )


class PortalLink(TenantOwnedModel):
    """Whose records an account may open."""

    account = models.ForeignKey(PortalAccount, on_delete=models.CASCADE, related_name="links")
    patient = models.ForeignKey("patients.Patient", on_delete=models.CASCADE, related_name="portal_links")
    relation = models.CharField(_("who it is"), max_length=6, choices=Relation.choices)
    #: A parent's view of a child ends on the day the child is eighteen.
    until = models.DateField(_("until"), null=True, blank=True)
    added_by = user_key()

    objects = TenantManager.from_queryset(LinkQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("portal access")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "account", "patient"], name="uniq_portal_link")
        ]

    def __str__(self):
        return f"{self.account}: {self.patient}"

    @property
    def is_self(self):
        return self.relation == Relation.SELF


class PortalInvite(TenantOwnedModel):
    """A code handed over at the desk, to somebody whose papers the desk has seen."""

    patient = models.ForeignKey("patients.Patient", on_delete=models.CASCADE, related_name="portal_invites")
    relation = models.CharField(_("who it is for"), max_length=6, choices=Relation.choices)
    code_hash = models.CharField(max_length=64, db_index=True, editable=False)
    expires_at = models.DateTimeField(_("works until"))
    used_at = models.DateTimeField(null=True, blank=True)
    used_by = models.ForeignKey(
        PortalAccount, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    made_by = user_key()

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("portal code")

    def __str__(self):
        return f"{self.patient} ({self.get_relation_display()})"

    @property
    def is_open(self):
        return self.used_at is None and self.expires_at > timezone.now()


class CodePurpose(models.TextChoices):
    JOIN = "join", _("Making an account")
    RESET = "reset", _("A new password")


class PortalCode(TenantOwnedModel):
    """A six figure code sent to a telephone or an email address, to show it is theirs."""

    purpose = models.CharField(max_length=5, choices=CodePurpose.choices)
    token = models.UUIDField(default=uuid.uuid4, editable=False, db_index=True)
    phone = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    full_name = models.CharField(max_length=150, blank=True)
    password = models.CharField(max_length=128, blank=True)
    code_hash = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    tries = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("sign-in code")

    def __str__(self):
        return f"{self.get_purpose_display()} {timezone.localtime(self.created_at):%Y-%m-%d %H:%M}"


class PayState(models.TextChoices):
    STARTED = "started", _("Not finished")
    PAID = "paid", _("Paid")
    FAILED = "failed", _("Not paid")
    HELD = "held", _("Needs looking at")


class OnlinePayment(TenantOwnedModel):
    """One trip to the payment company, from the moment somebody presses Pay.

    The row is there first. If their browser closes on the way back, this is what lets us ask
    the company what became of it.
    """

    reference = models.UUIDField(default=uuid.uuid4, editable=False, db_index=True)
    account = models.ForeignKey(PortalAccount, on_delete=models.SET_NULL, null=True, related_name="payments")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="online_payments")
    bill = models.ForeignKey("billing.Bill", on_delete=models.PROTECT, related_name="online_payments")
    amount = models.DecimalField(_("amount"), max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3)
    pay_by = models.CharField(_("through"), max_length=10, choices=PayBy.choices)
    is_live = models.BooleanField(default=False)
    state = models.CharField(_("state"), max_length=7, choices=PayState.choices, default=PayState.STARTED)
    #: The company's number: for the visit, then for the money.
    session_ref = models.CharField(max_length=200, blank=True)
    their_ref = models.CharField(_("the company's number"), max_length=120, blank=True)
    they_say = models.DecimalField(
        _("what they say was paid"), max_digits=12, decimal_places=2, null=True, blank=True
    )
    their_currency = models.CharField(max_length=10, blank=True)
    receipt = models.ForeignKey(
        "billing.Receipt", on_delete=models.PROTECT, null=True, blank=True, related_name="online_payments"
    )
    error = models.CharField(_("what went wrong"), max_length=250, blank=True)
    paid_at = models.DateTimeField(_("paid"), null=True, blank=True)
    checked_at = models.DateTimeField(_("last asked about"), null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = _("online payment")
        indexes = [models.Index(fields=["tenant", "state", "created_at"])]

    def __str__(self):
        return f"{self.bill} {self.amount}"

    def get_absolute_url(self):
        return reverse("online:payment", args=[self.pk])

    @property
    def state_class(self):
        return {"paid": "badge-success", "failed": "badge-muted", "held": "badge-danger"}.get(
            self.state, "badge-info"
        )
