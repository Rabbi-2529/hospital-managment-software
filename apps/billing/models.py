"""What patients owe, what they have paid, and who is paying the rest.

Not `apps.subscriptions`, which is what the hospital owes the platform.

How the pieces fit:

* A **charge** is made by whoever did the work: the clinic, the lab, the ward. Those rows
  stay where they are. `charges.py` finds the ones nobody has billed yet.
* A **bill** gathers charges, for an outpatient visit or for a whole stay. Until it is
  issued it can be changed. After that the only way down is a `CreditNote`.
* Money in is a `Receipt` (split over as many `ReceiptPart`s as the patient has cards),
  money out is a `Refund`, and both belong to somebody's `CashShift`.
* When an insurer or an employer pays part, a `Claim` carries that part, and a
  `Settlement` is their cheque arriving.

The totals on `Bill` are kept so that a list of debtors does not add up every receipt in
the hospital. `ledger.refresh` is the only thing that writes them, and it always works
them out again from the rows underneath.
"""

from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TenantManager, TenantOwnedModel, TenantQuerySet

ZERO = Decimal("0.00")
CENT = Decimal("0.01")


def money(value):
    return Decimal(value or 0).quantize(CENT)


def _user(**kwargs):
    return models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+", **kwargs
    )


def _money(label, **kwargs):
    kwargs.setdefault("default", 0)
    return models.DecimalField(label, max_digits=14, decimal_places=2, **kwargs)


def _sum_of_money(label, **kwargs):
    """An amount somebody hands over, so never nothing."""
    return _money(label, default=None, validators=[MinValueValidator(CENT)], **kwargs)


class NumberedModel(TenantOwnedModel):
    number = models.CharField(_("number"), max_length=30, blank=True)

    class Meta:
        abstract = True

    def __str__(self):
        return self.number


def _unique_number(name):
    return models.UniqueConstraint(
        fields=["tenant", "number"], condition=Q(number__gt=""), name=f"uniq_{name}_number_per_tenant"
    )


# ------------------------------------------------------------------------ bills


class LineKind(models.TextChoices):
    CONSULTATION = "consultation", _("Consultation")
    EMERGENCY = "emergency", _("Emergency")
    BED = "bed", _("Bed")
    NURSING = "nursing", _("Nursing")
    VISIT = "visit", _("Doctor's visit")
    LAB = "lab", _("Laboratory")
    IMAGING = "imaging", _("Imaging")
    THEATRE = "theatre", _("Operation")
    PHARMACY = "pharmacy", _("Medicines")
    BLOOD = "blood", _("Blood")
    AMBULANCE = "ambulance", _("Ambulance")
    SERVICE = "service", _("Service")
    PACKAGE = "package", _("Package")


class BillKind(models.TextChoices):
    OPD = "opd", _("Outpatient")
    IPD = "ipd", _("Inpatient")


class BillStatus(models.TextChoices):
    DRAFT = "draft", _("Being made up")
    ISSUED = "issued", _("Issued")
    CANCELLED = "cancelled", _("Cancelled")


class DiscountState(models.TextChoices):
    NONE = "", _("No discount")
    WAITING = "waiting", _("Waiting for approval")
    GIVEN = "given", _("Given")


class BillQuerySet(TenantQuerySet):
    def issued(self):
        return self.filter(status=BillStatus.ISSUED)

    def owing(self):
        """The patient still owes something. What an insurer owes is on the claim."""
        return self.issued().filter(due__gt=0)

    def waiting_for_approval(self):
        return self.filter(status=BillStatus.DRAFT, discount_state=DiscountState.WAITING)


class Bill(NumberedModel):
    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="bills")
    admission = models.ForeignKey(
        "ipd.Admission", on_delete=models.PROTECT, null=True, blank=True, related_name="bills"
    )
    kind = models.CharField(_("kind"), max_length=5, choices=BillKind.choices, default=BillKind.OPD)
    status = models.CharField(
        _("status"), max_length=10, choices=BillStatus.choices, default=BillStatus.DRAFT
    )
    created_by = _user()
    issued_at = models.DateTimeField(_("issued"), null=True, blank=True)
    issued_by = _user()
    cancelled_at = models.DateTimeField(_("cancelled"), null=True, blank=True)
    cancelled_by = _user()
    cancel_reason = models.CharField(_("why it was cancelled"), max_length=200, blank=True)

    # ---- the discount, kept as it was asked for so it can be worked out again
    discount_state = models.CharField(max_length=8, choices=DiscountState.choices, blank=True)
    discount_percent = models.DecimalField(
        _("discount (%)"), max_digits=5, decimal_places=2, null=True, blank=True
    )
    discount_asked = _money(_("discount asked for"))
    discount_reason = models.ForeignKey(
        "masters.DiscountReason", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    discount_note = models.CharField(_("note on the discount"), max_length=200, blank=True)
    discount_by = _user()
    discount_approved_by = _user()

    # ---- the figures, written by ledger.py and nothing else
    gross = _money(_("charges"))
    covered = _money(_("inside a package"))
    discount = _money(_("discount"))
    tax = _money(_("tax"))
    total = _money(_("total"))
    credited = _money(_("credit notes"))
    payer_share = _money(_("the insurer's part"))
    payer_due = _money(_("owed by the insurer"))
    written_off = _money(_("written off"))
    paid = _money(_("paid"))
    due = _money(_("owed by the patient"))

    objects = TenantManager.from_queryset(BillQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = _("bill")
        constraints = [
            _unique_number("bill"),
            models.UniqueConstraint(
                fields=["tenant", "admission"],
                condition=Q(kind="ipd") & ~Q(status="cancelled"),
                name="uniq_stay_bill_per_admission",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "status", "due"]),
            models.Index(fields=["tenant", "patient", "-created_at"]),
            models.Index(fields=["tenant", "-issued_at"]),
        ]
        permissions = [
            ("approve_bill", "Can approve a discount, or not charge for something"),
            ("cancel_bill", "Can cancel an issued bill"),
            ("writeoff_bill", "Can write off what a patient or an insurer will not pay"),
            ("report_bill", "Can see collections, dues and everybody's counters"),
        ]

    def __str__(self):
        return self.number or str(_("Draft bill"))

    def get_absolute_url(self):
        return reverse("billing:bill", kwargs={"pk": self.pk})

    @property
    def is_draft(self):
        return self.status == BillStatus.DRAFT

    @property
    def is_issued(self):
        return self.status == BillStatus.ISSUED

    @property
    def net(self):
        """What is being asked for altogether, after credit notes."""
        return money(self.total - self.credited)

    @property
    def patient_share(self):
        return money(self.net - self.payer_share)

    @property
    def overpaid(self):
        return money(max(-self.due, 0))

    @property
    def state(self):
        """One word for a list: what is left to happen to it."""
        if self.status != BillStatus.ISSUED:
            return {
                "label": self.get_status_display(),
                "css": "badge-warning" if self.is_draft else "badge-muted",
            }
        if self.due > 0:
            label = _("Part paid") if self.paid > 0 else _("Not paid")
            return {"label": label, "css": "badge-danger"}
        if self.due < 0:
            return {"label": _("Overpaid"), "css": "badge-warning"}
        if self.payer_due > 0:
            return {"label": _("Waiting for the insurer"), "css": "badge-info"}
        return {"label": _("Settled"), "css": "badge-success"}


class BillLineQuerySet(TenantQuerySet):
    def standing(self):
        return self.filter(is_standing=True)


class BillLine(TenantOwnedModel):
    """One thing charged for. `source_key` says which, so nothing is billed twice."""

    bill = models.ForeignKey(Bill, on_delete=models.CASCADE, related_name="lines")
    kind = models.CharField(_("kind"), max_length=12, choices=LineKind.choices)
    service = models.ForeignKey(
        "masters.Service", on_delete=models.PROTECT, null=True, blank=True, related_name="bill_lines"
    )
    #: Who did the work, and who sent the patient for it. Commission is paid on both.
    doctor = models.ForeignKey(
        "staff.Doctor", on_delete=models.PROTECT, null=True, blank=True, related_name="bill_lines"
    )
    referrer = models.ForeignKey(
        "staff.Doctor", on_delete=models.PROTECT, null=True, blank=True, related_name="referred_lines"
    )
    description = models.CharField(_("description"), max_length=200)
    charged_on = models.DateField(_("date"), default=timezone.localdate)
    quantity = models.PositiveIntegerField(
        _("quantity"), default=1, validators=[MinValueValidator(1), MaxValueValidator(100000)]
    )
    #: Below nought for something returned.
    unit_price = models.DecimalField(_("price"), max_digits=14, decimal_places=2)
    gross = _money(_("charge"))
    package = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="covers"
    )
    covered = _money(_("inside the package"))
    allow_discount = models.BooleanField(default=True)
    discount = _money(_("discount"))
    tax_name = models.CharField(max_length=60, blank=True)
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    tax_inclusive = models.BooleanField(default=False)
    tax = _money(_("tax"))
    amount = _money(_("amount"))
    credited = _money(_("credited"))

    source_key = models.CharField(_("source"), max_length=60, blank=True, editable=False)
    #: False once the bill is cancelled, which sets what it charged for free again.
    is_standing = models.BooleanField(default=True)
    added_by = _user()

    objects = TenantManager.from_queryset(BillLineQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["charged_on", "pk"]
        verbose_name = _("bill line")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "source_key"],
                condition=Q(source_key__gt="", is_standing=True),
                name="uniq_billline_source",
            ),
        ]

    def __str__(self):
        return f"{self.description}: {self.amount}"

    @property
    def net(self):
        """What the hospital itself earns on the line: no tax in it, discount out of it."""
        return money(self.amount - self.tax)

    @property
    def left_to_credit(self):
        return money(self.amount - self.credited)


class WaivedCharge(TenantOwnedModel):
    """A charge somebody decided not to make, so it stops being offered for billing."""

    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="waived_charges")
    source_key = models.CharField(max_length=60)
    description = models.CharField(_("description"), max_length=200)
    amount = _money(_("amount"))
    reason = models.CharField(_("why"), max_length=200)
    waived_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("charge not made")
        verbose_name_plural = _("charges not made")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "source_key"], name="uniq_waived_source"),
        ]

    def __str__(self):
        return self.description


class CreditNote(NumberedModel):
    """Takes something off a bill that has already been issued."""

    bill = models.ForeignKey(Bill, on_delete=models.PROTECT, related_name="credit_notes")
    reason = models.CharField(_("why"), max_length=200)
    amount = _money(_("amount"))
    written_at = models.DateTimeField(_("written"), default=timezone.now)
    written_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-written_at", "-pk"]
        verbose_name = _("credit note")
        constraints = [_unique_number("creditnote")]


class CreditNoteLine(TenantOwnedModel):
    note = models.ForeignKey(CreditNote, on_delete=models.CASCADE, related_name="lines")
    line = models.ForeignKey(BillLine, on_delete=models.PROTECT, related_name="credits")
    amount = _sum_of_money(_("amount"))

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("credit note line")

    def __str__(self):
        return f"{self.line.description}: {self.amount}"


class WriteOff(TenantOwnedModel):
    """Money the hospital has stopped expecting. The bill is right; nobody will pay it."""

    bill = models.ForeignKey(Bill, on_delete=models.PROTECT, related_name="write_offs")
    #: Set when it is the insurer who will not pay, rather than the patient.
    claim = models.ForeignKey(
        "Claim", on_delete=models.PROTECT, null=True, blank=True, related_name="write_offs"
    )
    amount = _sum_of_money(_("amount"))
    reason = models.CharField(_("why"), max_length=200)
    written_at = models.DateTimeField(_("when"), default=timezone.now)
    written_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-written_at"]
        verbose_name = _("write-off")

    def __str__(self):
        return f"{self.bill}: {self.amount}"


class DueNote(TenantOwnedModel):
    """Somebody rang about the money, and this is what was said."""

    bill = models.ForeignKey(Bill, on_delete=models.CASCADE, related_name="due_notes")
    note = models.CharField(_("what they said"), max_length=250)
    promised_on = models.DateField(_("will pay on"), null=True, blank=True)
    written_at = models.DateTimeField(_("when"), default=timezone.now)
    written_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-written_at", "-pk"]
        verbose_name = _("follow-up")

    def __str__(self):
        return self.note


# --------------------------------------------------------------------- packages


class Package(TenantOwnedModel):
    """One price for a list of things. The price is the service's, like any other."""

    service = models.ForeignKey(
        "masters.Service", on_delete=models.CASCADE, related_name="packages", verbose_name=_("sold as")
    )
    note = models.CharField(_("what the patient is told"), max_length=250, blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["service__name"]
        verbose_name = _("package")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "service"], name="uniq_package_per_service"),
        ]

    def __str__(self):
        return str(self.service)


class PackageItem(TenantOwnedModel):
    """One thing a package includes: a service, or a whole kind of charge, up to a limit."""

    package = models.ForeignKey(Package, on_delete=models.CASCADE, related_name="items")
    kind = models.CharField(_("everything under"), max_length=12, choices=LineKind.choices, blank=True)
    service = models.ForeignKey(
        "masters.Service", on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )
    max_quantity = models.PositiveIntegerField(
        _("up to how many"), null=True, blank=True, help_text=_("Blank is no limit.")
    )
    max_amount = models.DecimalField(
        _("up to what amount"), max_digits=14, decimal_places=2, null=True, blank=True
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("thing in a package")
        constraints = [
            models.CheckConstraint(
                condition=Q(kind="", service__isnull=False) | Q(kind__gt="", service__isnull=True),
                name="packageitem_kind_or_service",
            ),
        ]

    def __str__(self):
        return str(self.service or self.get_kind_display())

    def matches(self, line):
        return line.service_id == self.service_id if self.service_id else line.kind == self.kind


# ----------------------------------------------------------------- the counter


class CashShift(NumberedModel):
    """One person at one drawer, from counting it at the start to counting it at the end."""

    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="cash_shifts")
    counter = models.CharField(_("counter"), max_length=60, blank=True)
    opened_at = models.DateTimeField(_("opened"), default=timezone.now)
    opening_cash = _money(_("cash in the drawer at the start"), validators=[MinValueValidator(ZERO)])
    closed_at = models.DateTimeField(_("closed"), null=True, blank=True)
    expected_cash = _money(_("should have held"), default=None, null=True, blank=True)
    counted_cash = _money(_("held"), default=None, null=True, blank=True)
    note = models.CharField(_("why it differs"), max_length=250, blank=True)
    handed_to = models.CharField(_("cash handed to"), max_length=120, blank=True)
    checked_at = models.DateTimeField(_("checked"), null=True, blank=True)
    checked_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-opened_at", "-pk"]
        verbose_name = _("counter shift")
        constraints = [
            _unique_number("cashshift"),
            models.UniqueConstraint(
                fields=["tenant", "user"],
                condition=Q(closed_at__isnull=True),
                name="uniq_open_shift_per_user",
            ),
        ]
        permissions = [("check_cashshift", "Can check and sign off somebody's closed counter")]

    def get_absolute_url(self):
        return reverse("billing:shift", kwargs={"pk": self.pk})

    @property
    def is_open(self):
        return self.closed_at is None

    @property
    def difference(self):
        return None if self.counted_cash is None else money(self.counted_cash - self.expected_cash)


class CashMove(TenantOwnedModel):
    """Cash in or out of the drawer that is not a patient's: to the bank, more change."""

    shift = models.ForeignKey(CashShift, on_delete=models.PROTECT, related_name="moves")
    #: Below nought for cash taken out.
    amount = _money(_("amount"), default=None)
    reason = models.CharField(_("what for"), max_length=200)
    moved_at = models.DateTimeField(_("when"), default=timezone.now)
    moved_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["moved_at", "pk"]
        verbose_name = _("cash in or out")

    def __str__(self):
        return f"{self.reason}: {self.amount}"


class ReceiptKind(models.TextChoices):
    PAYMENT = "payment", _("Payment")
    DEPOSIT = "deposit", _("Deposit")


class ReceiptQuerySet(TenantQuerySet):
    def standing(self):
        return self.filter(voided_at__isnull=True)

    def deposits(self):
        return self.standing().filter(kind=ReceiptKind.DEPOSIT)


class Receipt(NumberedModel):
    """Money in: for one bill, or held for a patient against what is to come."""

    kind = models.CharField(_("for"), max_length=8, choices=ReceiptKind.choices)
    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="receipts")
    bill = models.ForeignKey(Bill, on_delete=models.PROTECT, null=True, blank=True, related_name="receipts")
    admission = models.ForeignKey(
        "ipd.Admission", on_delete=models.PROTECT, null=True, blank=True, related_name="deposits"
    )
    amount = _sum_of_money(_("amount"))
    paid_by_name = models.CharField(
        _("paid by"), max_length=120, blank=True, help_text=_("If it was not the patient.")
    )
    note = models.CharField(_("note"), max_length=200, blank=True)
    taken_at = models.DateTimeField(_("taken"), default=timezone.now)
    taken_by = _user()
    #: Empty for money that came in online: it went through nobody's drawer.
    shift = models.ForeignKey(
        CashShift, on_delete=models.PROTECT, null=True, blank=True, related_name="receipts"
    )
    voided_at = models.DateTimeField(_("struck out"), null=True, blank=True)
    voided_by = _user()
    void_reason = models.CharField(_("why it was struck out"), max_length=200, blank=True)

    objects = TenantManager.from_queryset(ReceiptQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-taken_at", "-pk"]
        verbose_name = _("receipt")
        constraints = [_unique_number("receipt")]
        indexes = [models.Index(fields=["tenant", "-taken_at"])]
        permissions = [("void_receipt", "Can strike out a receipt entered by mistake")]

    @property
    def payer_name(self):
        return self.paid_by_name or self.patient.full_name

    @property
    def used(self):
        return money(sum(use.amount for use in self.uses.all() if use.undone_at is None))

    @property
    def refunded(self):
        return money(sum(r.amount for r in self.refunds.all() if r.holds_money))

    @property
    def left(self):
        """What is still held, for a deposit. Nothing for an ordinary payment."""
        if self.kind != ReceiptKind.DEPOSIT or self.voided_at:
            return money(0)
        return money(self.amount - self.used - self.refunded)


class ReceiptPart(TenantOwnedModel):
    """One way some of it was paid. Half in cash and half by bKash is two of these."""

    receipt = models.ForeignKey(Receipt, on_delete=models.CASCADE, related_name="parts")
    mode = models.ForeignKey(
        "masters.PaymentMode", on_delete=models.PROTECT, related_name="+", verbose_name=_("paid by")
    )
    amount = _sum_of_money(_("amount"))
    reference = models.CharField(_("cheque or transaction number"), max_length=60, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("part of a payment")

    def __str__(self):
        return f"{self.mode} {self.amount}"


class DepositUse(TenantOwnedModel):
    """Some of a deposit put towards a bill."""

    deposit = models.ForeignKey(Receipt, on_delete=models.PROTECT, related_name="uses")
    bill = models.ForeignKey(Bill, on_delete=models.PROTECT, related_name="deposit_uses")
    amount = _sum_of_money(_("amount"))
    used_at = models.DateTimeField(_("when"), default=timezone.now)
    used_by = _user()
    undone_at = models.DateTimeField(null=True, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["used_at", "pk"]
        verbose_name = _("deposit used")

    def __str__(self):
        return f"{self.deposit} to {self.bill}: {self.amount}"


class RefundStatus(models.TextChoices):
    ASKED = "asked", _("Waiting for approval")
    APPROVED = "approved", _("To be paid out")
    PAID = "paid", _("Paid out")
    REFUSED = "refused", _("Refused")


class Refund(NumberedModel):
    """Money out. One person asks, another agrees, and the counter pays."""

    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="refunds")
    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="+")
    #: One or the other: too much paid on a bill, or a deposit not needed.
    bill = models.ForeignKey(Bill, on_delete=models.PROTECT, null=True, blank=True, related_name="refunds")
    deposit = models.ForeignKey(
        Receipt, on_delete=models.PROTECT, null=True, blank=True, related_name="refunds"
    )
    amount = _sum_of_money(_("amount"))
    reason = models.CharField(_("why"), max_length=200)
    status = models.CharField(
        _("status"), max_length=8, choices=RefundStatus.choices, default=RefundStatus.ASKED
    )
    asked_at = models.DateTimeField(_("asked"), default=timezone.now)
    asked_by = _user()
    decided_at = models.DateTimeField(_("decided"), null=True, blank=True)
    decided_by = _user()
    decision_note = models.CharField(_("note"), max_length=200, blank=True)
    paid_at = models.DateTimeField(_("paid out"), null=True, blank=True)
    paid_by = _user()
    paid_to = models.CharField(_("paid to"), max_length=120, blank=True)
    mode = models.ForeignKey(
        "masters.PaymentMode", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    reference = models.CharField(_("cheque or transaction number"), max_length=60, blank=True)
    shift = models.ForeignKey(
        CashShift, on_delete=models.PROTECT, null=True, blank=True, related_name="refunds"
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-asked_at", "-pk"]
        verbose_name = _("refund")
        constraints = [
            _unique_number("refund"),
            models.CheckConstraint(
                condition=Q(bill__isnull=False, deposit__isnull=True)
                | Q(bill__isnull=True, deposit__isnull=False),
                name="refund_bill_or_deposit",
            ),
        ]
        permissions = [
            ("approve_refund", "Can approve or refuse a refund"),
            ("pay_refund", "Can pay an approved refund out of the drawer"),
        ]

    @property
    def holds_money(self):
        """Promised or gone: either way it cannot be refunded a second time."""
        return self.status != RefundStatus.REFUSED

    @property
    def status_class(self):
        return {
            RefundStatus.ASKED: "badge-warning",
            RefundStatus.APPROVED: "badge-info",
            RefundStatus.PAID: "badge-success",
        }.get(self.status, "badge-muted")


# -------------------------------------------------------- insurers and employers


class ClaimStatus(models.TextChoices):
    OPEN = "open", _("Being prepared")
    PREAUTH = "preauth", _("Waiting for pre-authorisation")
    AUTHORISED = "authorised", _("Pre-authorised")
    SUBMITTED = "submitted", _("Sent to them")
    QUERIED = "queried", _("They have a question")
    SETTLED = "settled", _("Settled")
    REJECTED = "rejected", _("Rejected")
    CANCELLED = "cancelled", _("Withdrawn")


#: Claims that carry no money: the patient owes it all.
DEAD_CLAIMS = (ClaimStatus.REJECTED, ClaimStatus.CANCELLED)


class ClaimQuerySet(TenantQuerySet):
    def live(self):
        return self.exclude(status__in=DEAD_CLAIMS)

    def unpaid(self):
        """Sent, and not all of it has come back."""
        return self.filter(status__in=[ClaimStatus.SUBMITTED, ClaimStatus.QUERIED])

    def to_send(self):
        """The bill is out and the insurer has not been told. Nobody pays a claim they never got."""
        ready = [ClaimStatus.OPEN, ClaimStatus.AUTHORISED]
        return self.filter(status__in=ready, bill__status=BillStatus.ISSUED)


class Claim(NumberedModel):
    """What somebody else is being asked to pay, from pre-authorisation to their cheque."""

    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="claims")
    policy = models.ForeignKey("patients.PatientInsurance", on_delete=models.PROTECT, related_name="claims")
    payer = models.ForeignKey("masters.Payer", on_delete=models.PROTECT, related_name="claims")
    admission = models.ForeignKey(
        "ipd.Admission", on_delete=models.PROTECT, null=True, blank=True, related_name="claims"
    )
    bill = models.ForeignKey(Bill, on_delete=models.PROTECT, null=True, blank=True, related_name="claims")
    status = models.CharField(
        _("status"), max_length=10, choices=ClaimStatus.choices, default=ClaimStatus.OPEN
    )

    preauth_asked = _money(_("asked them to agree to"))
    preauth_ref = models.CharField(_("their approval number"), max_length=60, blank=True)
    preauth_amount = _money(_("agreed beforehand"), default=None, null=True, blank=True)
    preauth_until = models.DateField(_("approval runs out"), null=True, blank=True)

    claimed = _money(_("claimed"))
    #: The amount was typed in, so it is not worked out again when the bill changes.
    claimed_by_hand = models.BooleanField(default=False)
    claim_ref = models.CharField(_("their claim number"), max_length=60, blank=True)
    submitted_on = models.DateField(_("sent on"), null=True, blank=True)
    due_on = models.DateField(_("should pay by"), null=True, blank=True)

    # Written by claims.py from the rows underneath.
    settled = _money(_("they have paid"))
    written_off = _money(_("written off"))
    back_to_patient = _money(_("now owed by the patient"))
    opened_by = _user()

    objects = TenantManager.from_queryset(ClaimQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = _("claim")
        constraints = [
            _unique_number("claim"),
            models.UniqueConstraint(
                fields=["tenant", "bill"],
                condition=Q(bill__isnull=False) & ~Q(status__in=["rejected", "cancelled"]),
                name="uniq_live_claim_per_bill",
            ),
        ]
        indexes = [models.Index(fields=["tenant", "status", "due_on"])]

    def get_absolute_url(self):
        return reverse("billing:claim", kwargs={"pk": self.pk})

    @property
    def is_live(self):
        return self.status not in DEAD_CLAIMS

    @property
    def share(self):
        """How much of the bill is theirs rather than the patient's."""
        return money(self.claimed - self.back_to_patient) if self.is_live else money(0)

    @property
    def balance(self):
        return money(self.share - self.settled - self.written_off)

    @property
    def is_late(self):
        waiting = self.status in (ClaimStatus.SUBMITTED, ClaimStatus.QUERIED)
        return bool(waiting and self.due_on and self.due_on < timezone.localdate() and self.balance > 0)

    @property
    def status_class(self):
        return {
            ClaimStatus.SETTLED: "badge-success",
            ClaimStatus.REJECTED: "badge-danger",
            ClaimStatus.CANCELLED: "badge-muted",
            ClaimStatus.QUERIED: "badge-danger",
            ClaimStatus.SUBMITTED: "badge-info",
            ClaimStatus.AUTHORISED: "badge-info",
        }.get(self.status, "badge-warning")


class ClaimEvent(TenantOwnedModel):
    claim = models.ForeignKey(Claim, on_delete=models.CASCADE, related_name="events")
    status = models.CharField(max_length=10, choices=ClaimStatus.choices)
    note = models.CharField(_("note"), max_length=250, blank=True)
    at = models.DateTimeField(_("when"), default=timezone.now)
    by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-at", "-pk"]
        verbose_name = _("claim event")

    def __str__(self):
        return f"{self.claim}: {self.get_status_display()}"


class Settlement(NumberedModel):
    """One payment from an insurer or an employer, usually for several claims at once."""

    payer = models.ForeignKey("masters.Payer", on_delete=models.PROTECT, related_name="settlements")
    amount = _sum_of_money(_("amount"))
    mode = models.ForeignKey("masters.PaymentMode", on_delete=models.PROTECT, related_name="+")
    reference = models.CharField(_("cheque or transaction number"), max_length=60, blank=True)
    received_on = models.DateField(_("received on"), default=timezone.localdate)
    note = models.CharField(_("note"), max_length=200, blank=True)
    entered_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-received_on", "-pk"]
        verbose_name = _("settlement")
        constraints = [_unique_number("settlement")]


class SettlementLine(TenantOwnedModel):
    settlement = models.ForeignKey(Settlement, on_delete=models.CASCADE, related_name="lines")
    claim = models.ForeignKey(Claim, on_delete=models.PROTECT, related_name="settlements")
    amount = _sum_of_money(_("amount"))

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("settlement line")

    def __str__(self):
        return f"{self.claim}: {self.amount}"


# ------------------------------------------------------------ doctors' commission


class CommissionPayout(NumberedModel):
    """A doctor paid for a period. What it paid for cannot be paid for again."""

    doctor = models.ForeignKey("staff.Doctor", on_delete=models.PROTECT, related_name="commission_payouts")
    amount = _money(_("amount"))
    mode = models.ForeignKey("masters.PaymentMode", on_delete=models.PROTECT, related_name="+")
    reference = models.CharField(_("cheque or transaction number"), max_length=60, blank=True)
    paid_on = models.DateField(_("paid on"), default=timezone.localdate)
    paid_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-paid_on", "-pk"]
        verbose_name = _("commission payment")
        constraints = [_unique_number("commissionpayout")]


class CommissionQuerySet(TenantQuerySet):
    def unpaid(self):
        return self.filter(payout__isnull=True)

    def ready(self):
        """Earned on a bill that has itself been paid, by the patient and the insurer."""
        return self.unpaid().filter(bill__due__lte=0, bill__payer_due__lte=0)


class CommissionEntry(TenantOwnedModel):
    """What one line of one bill earned one doctor. Below nought when it was credited."""

    doctor = models.ForeignKey("staff.Doctor", on_delete=models.PROTECT, related_name="commission_entries")
    bill = models.ForeignKey(Bill, on_delete=models.PROTECT, related_name="commission")
    line = models.ForeignKey(BillLine, on_delete=models.PROTECT, related_name="commission")
    rule = models.CharField(_("under"), max_length=120)
    base = _money(_("on"))
    amount = _money(_("amount"))
    earned_on = models.DateField(_("earned"), default=timezone.localdate)
    payout = models.ForeignKey(
        CommissionPayout, on_delete=models.PROTECT, null=True, blank=True, related_name="entries"
    )

    objects = TenantManager.from_queryset(CommissionQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["earned_on", "pk"]
        verbose_name = _("commission")
        indexes = [models.Index(fields=["tenant", "doctor", "payout"])]

    def __str__(self):
        return f"{self.doctor}: {self.amount}"
