"""The commercial relationship between the platform and each hospital.

Two kinds of model live here, and the difference matters for tenancy:

* **Platform-owned** (`Plan`) -- one catalogue for the whole installation. Exempt from
  `TenantOwnedModel` and listed in `settings.TENANCY_EXEMPT_MODELS` with that reason.
* **Hospital-owned** (`PlatformInvoice`, `PlatformPayment`, `SubscriptionEvent`) --
  tenant-owned on purpose, even though the platform team creates them. A hospital can
  then see its own invoices and its own history through ordinary scoped queries, and the
  platform console reaches across hospitals with the tenancy bypass, which only it may use.
"""

from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TenantOwnedModel, TimeStampedModel
from apps.core.tenancy import TenantMissingError, get_current_tenant, is_tenant_bypassed

from .features import MODULE_KEYS, normalise


class BillingPeriod(models.TextChoices):
    MONTHLY = "monthly", _("Monthly")
    QUARTERLY = "quarterly", _("Quarterly")
    YEARLY = "yearly", _("Yearly")


PERIOD_DAYS = {
    BillingPeriod.MONTHLY: 30,
    BillingPeriod.QUARTERLY: 91,
    BillingPeriod.YEARLY: 365,
}

#: Months per period, used for MRR. A yearly plan at 12,000 is 1,000 a month.
PERIOD_MONTHS = {
    BillingPeriod.MONTHLY: 1,
    BillingPeriod.QUARTERLY: 3,
    BillingPeriod.YEARLY: 12,
}


class Plan(TimeStampedModel):
    """One sellable package. Shared by every hospital, so not tenant-owned.

    `limits` of 0 mean unlimited -- a hospital on an Enterprise plan should not hit a
    cap because someone forgot to raise a number.
    """

    name = models.CharField(_("plan"), max_length=60)
    slug = models.SlugField(_("slug"), unique=True)
    tagline = models.CharField(_("tagline"), max_length=140, blank=True)
    description = models.TextField(_("description"), blank=True)

    price = models.DecimalField(
        _("price"),
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    currency = models.CharField(_("currency"), max_length=3, default="BDT")
    period = models.CharField(
        _("billing period"), max_length=10, choices=BillingPeriod.choices, default=BillingPeriod.MONTHLY
    )
    trial_days = models.PositiveIntegerField(_("trial days"), default=14)

    modules = models.JSONField(
        _("modules"), default=list, blank=True, help_text=_("Keys from apps.subscriptions.features.MODULES.")
    )

    max_branches = models.PositiveIntegerField(_("branches"), default=1, help_text=_("0 means unlimited."))
    max_users = models.PositiveIntegerField(
        _("staff accounts"), default=10, help_text=_("0 means unlimited.")
    )
    max_beds = models.PositiveIntegerField(_("beds"), default=0, help_text=_("0 means unlimited."))
    max_patients = models.PositiveIntegerField(_("patients"), default=0, help_text=_("0 means unlimited."))
    storage_mb = models.PositiveIntegerField(
        _("storage (MB)"), default=1024, help_text=_("0 means unlimited.")
    )

    is_public = models.BooleanField(
        _("show on the pricing page"),
        default=True,
        help_text=_("Turn off for a bespoke plan you negotiate privately."),
    )
    is_active = models.BooleanField(
        _("available"), default=True, help_text=_("Off means no new hospital can be put on it.")
    )
    is_featured = models.BooleanField(_("highlight"), default=False)
    sort_order = models.PositiveIntegerField(_("order"), default=0)

    class Meta:
        ordering = ["sort_order", "price"]
        verbose_name = _("plan")
        verbose_name_plural = _("plans")

    @classmethod
    def default_for_signup(cls):
        """The plan a self-serve trial starts on when the visitor picked none.

        Featured first, then the cheapest public plan. Returning None would mean
        provisioning a hospital with no trial, which locks it on arrival.
        """
        public = cls.objects.filter(is_active=True, is_public=True)
        return public.filter(is_featured=True).first() or public.order_by("price").first()

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        self.modules = normalise(self.modules)
        super().save(*args, **kwargs)

    @property
    def period_days(self):
        return PERIOD_DAYS.get(self.period, 30)

    @property
    def monthly_price(self):
        """Price normalised to one month, so plans on different periods can be summed."""
        months = PERIOD_MONTHS.get(self.period, 1)
        return (self.price / months).quantize(Decimal("0.01"))

    def has_module(self, key):
        return key in (self.modules or [])

    @property
    def sees_patients(self):
        """Does a business on this plan look after patients at all?"""
        from .features import CLINICAL

        return any(self.has_module(key) for key in (*CLINICAL, "portal"))

    @property
    def is_shop(self):
        """A medicine shop's plan: the pharmacy and no patients' care."""
        return self.has_module("pharmacy") and not any(
            self.has_module(key) for key in ("opd", "ipd", "emergency", "lab", "radiology")
        )

    def limits(self):
        return {
            "branches": self.max_branches,
            "users": self.max_users,
            "beds": self.max_beds,
            "patients": self.max_patients,
            "storage_mb": self.storage_mb,
        }

    def missing_modules(self):
        return [key for key in MODULE_KEYS if key not in (self.modules or [])]


class InvoiceStatus(models.TextChoices):
    DRAFT = "draft", _("Draft")
    SENT = "sent", _("Sent")
    PAID = "paid", _("Paid")
    OVERDUE = "overdue", _("Overdue")
    VOID = "void", _("Void")


class PlatformInvoice(TenantOwnedModel):
    """What the platform bills a hospital for its subscription.

    Not the hospital's own patient billing (Phase 17) -- this is the SaaS fee.
    """

    number = models.CharField(_("invoice no"), max_length=30)
    plan = models.ForeignKey(
        "subscriptions.Plan", on_delete=models.PROTECT, related_name="invoices", verbose_name=_("plan")
    )
    period_start = models.DateField(_("period from"))
    period_end = models.DateField(_("period to"))
    issued_on = models.DateField(_("issued"), default=timezone.localdate)
    due_on = models.DateField(_("due"))

    amount = models.DecimalField(_("amount"), max_digits=12, decimal_places=2)
    discount = models.DecimalField(_("discount"), max_digits=12, decimal_places=2, default=Decimal("0.00"))
    tax = models.DecimalField(_("tax"), max_digits=12, decimal_places=2, default=Decimal("0.00"))
    currency = models.CharField(_("currency"), max_length=3, default="BDT")

    status = models.CharField(
        _("status"), max_length=10, choices=InvoiceStatus.choices, default=InvoiceStatus.DRAFT
    )
    note = models.TextField(_("note"), blank=True)

    class Meta:
        ordering = ["-issued_on", "-id"]
        verbose_name = _("subscription invoice")
        verbose_name_plural = _("subscription invoices")
        constraints = [
            # Per hospital, not per installation: two hospitals may both have INV-0001.
            models.UniqueConstraint(fields=["tenant", "number"], name="uniq_platform_invoice_number"),
        ]

    def __str__(self):
        return self.number

    @property
    def total(self):
        return (self.amount - self.discount + self.tax).quantize(Decimal("0.01"))

    @property
    def paid_amount(self):
        """What has been received against this invoice.

        Related managers are tenant-scoped like everything else, so reading this with no
        active tenant and no bypass would quietly return zero and report a fully paid
        invoice as unpaid. Everywhere else in the project failing closed means "no
        rows"; for money it has to mean "stop", because a wrong number here is worse
        than an error.
        """
        if get_current_tenant() is None and not is_tenant_bypassed():
            raise TenantMissingError(
                "Reading an invoice balance needs an active tenant. Wrap the call in "
                "apps.core.tenancy.tenant_context(invoice.tenant), or lift scoping as "
                "the platform console does."
            )
        return sum((p.amount for p in self.payments.all()), Decimal("0.00"))

    @property
    def balance(self):
        return (self.total - self.paid_amount).quantize(Decimal("0.01"))

    @property
    def is_settled(self):
        return self.balance <= Decimal("0.00")

    def recalculate_status(self, save=True):
        """Keeps status in step with payments and the due date."""
        if self.status == InvoiceStatus.VOID:
            return self.status
        if self.is_settled and self.status != InvoiceStatus.DRAFT:
            self.status = InvoiceStatus.PAID
        elif self.status in {InvoiceStatus.SENT, InvoiceStatus.OVERDUE}:
            self.status = InvoiceStatus.OVERDUE if self.due_on < timezone.localdate() else InvoiceStatus.SENT
        if save:
            self.save(update_fields=["status", "updated_at"])
        return self.status


class PaymentMethod(models.TextChoices):
    BANK = "bank", _("Bank transfer")
    BKASH = "bkash", _("bKash")
    NAGAD = "nagad", _("Nagad")
    CARD = "card", _("Card")
    CASH = "cash", _("Cash")
    ADJUSTMENT = "adjustment", _("Adjustment")


class PlatformPayment(TenantOwnedModel):
    """A payment received against a subscription invoice."""

    invoice = models.ForeignKey(
        "subscriptions.PlatformInvoice",
        on_delete=models.CASCADE,
        related_name="payments",
        verbose_name=_("invoice"),
    )
    paid_on = models.DateField(_("paid on"), default=timezone.localdate)
    amount = models.DecimalField(_("amount"), max_digits=12, decimal_places=2)
    method = models.CharField(
        _("method"), max_length=12, choices=PaymentMethod.choices, default=PaymentMethod.BANK
    )
    reference = models.CharField(_("reference"), max_length=80, blank=True)
    note = models.CharField(_("note"), max_length=200, blank=True)
    recorded_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["-paid_on", "-id"]
        verbose_name = _("subscription payment")
        verbose_name_plural = _("subscription payments")

    def __str__(self):
        return f"{self.amount} on {self.paid_on}"


class EventKind(models.TextChoices):
    CREATED = "created", _("Hospital created")
    PLAN_CHANGED = "plan_changed", _("Plan changed")
    EXTENDED = "extended", _("Access extended")
    SUSPENDED = "suspended", _("Suspended")
    REACTIVATED = "reactivated", _("Reactivated")
    CANCELLED = "cancelled", _("Cancelled")
    TRIAL_STARTED = "trial_started", _("Trial started")
    NOTE = "note", _("Note")


class SubscriptionEvent(TenantOwnedModel):
    """Why a hospital's access is what it is.

    Tenant-owned so the hospital can see its own history; the platform console reads
    every hospital's at once.
    """

    kind = models.CharField(_("event"), max_length=20, choices=EventKind.choices)
    summary = models.CharField(_("summary"), max_length=200)
    detail = models.TextField(_("detail"), blank=True)
    actor = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = _("subscription event")
        verbose_name_plural = _("subscription events")

    def __str__(self):
        return f"{self.get_kind_display()}: {self.summary}"
