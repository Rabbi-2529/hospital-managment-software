"""The pharmacy: what is on the shelf, how it got there and where it went.

The medicine itself is `masters.Medicine`, the list doctors already prescribe from.
This app hangs stock off it.

Three rules hold the rest together:

* **Stock is counted in single units**, tablets and not boxes. Packs exist only on the
  buying side, where the supplier's paper is written in them.
* **Every change in stock is a `StockMove`.** `StockLevel` is the running total of the
  moves for one batch in one store, kept so a counter sale does not add up a ledger.
  Only `stock.py` writes either.
* **A batch is one delivery line.** The same batch number delivered twice at two prices
  is two batches here, which is what makes the cost of a sale exact.
"""

from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q, Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from apps.core.models import TenantManager, TenantOwnedModel, TenantQuerySet

ZERO = Decimal("0.00")


class PackUnit(models.TextChoices):
    """How a medicine is asked for at the till. Stock is counted in pieces whatever."""

    PIECE = "piece", _("Piece")
    STRIP = "strip", _("Strip")
    BOX = "box", _("Box")


CENT = Decimal("0.01")
#: Warn this long before a batch expires.
NEAR_EXPIRY_DAYS = 90


def money(value):
    return Decimal(value or 0).quantize(CENT)


def _user(**kwargs):
    return models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+", **kwargs
    )


class ActiveQuerySet(TenantQuerySet):
    def active(self):
        return self.filter(is_active=True)


class NumberedModel(TenantOwnedModel):
    """Something with a number of its own, unique within the hospital."""

    number = models.CharField(_("number"), max_length=30, blank=True)

    class Meta:
        abstract = True

    def __str__(self):
        return self.number


def _unique_number(name):
    return models.UniqueConstraint(
        fields=["tenant", "number"], condition=Q(number__gt=""), name=f"uniq_{name}_number_per_tenant"
    )


# ------------------------------------------------------------------------ lists


ROUNDING_CHOICES = [
    (Decimal("0.00"), _("Do not round")),
    (Decimal("0.50"), _("50 paisa")),
    (Decimal("1.00"), _("1 taka")),
    (Decimal("5.00"), _("5 taka")),
]


class Store(TenantOwnedModel):
    """Somewhere stock is kept: the main pharmacy, the theatre cupboard."""

    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="stores")
    name = models.CharField(_("name"), max_length=80)
    code = models.CharField(_("code"), max_length=15)
    sells = models.BooleanField(
        _("has a counter"), default=True, help_text=_("Untick for a store that only supplies other stores.")
    )
    #: The till's own sums: added on top of what is left after discounts, then rounded.
    vat_percent = models.DecimalField(
        _("VAT %"),
        max_digits=5,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(ZERO), MaxValueValidator(100)],
        help_text=_("Added at the till. Nought when prices already include it."),
    )
    round_to = models.DecimalField(
        _("round the total to"),
        max_digits=4,
        decimal_places=2,
        choices=ROUNDING_CHOICES,
        default=ZERO,
        help_text=_("To the nearest. Nought leaves it to the paisa."),
    )
    #: Loyalty points. Nought points per hundred means this store gives none.
    points_per_100 = models.DecimalField(
        _("points for every 100 taka"),
        max_digits=5,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(ZERO)],
        help_text=_("What a customer earns on what they pay. Nought gives no points."),
    )
    point_value = models.DecimalField(
        _("one point is worth"),
        max_digits=6,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(ZERO)],
        help_text=_("In taka, when a customer pays with points. Nought means points cannot be spent here."),
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-sells", "name"]
        verbose_name = _("store")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_store_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class Supplier(TenantOwnedModel):
    name = models.CharField(_("name"), max_length=120)
    contact_name = models.CharField(_("contact"), max_length=100, blank=True)
    phone = models.CharField(_("phone"), max_length=30, blank=True)
    email = models.EmailField(_("email"), blank=True)
    address = models.CharField(_("address"), max_length=250, blank=True)
    credit_days = models.PositiveSmallIntegerField(
        _("days to pay"), default=30, help_text=_("Sets the due date on their invoices.")
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("supplier")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "name"], name="uniq_supplier_name_per_tenant"),
        ]

    def __str__(self):
        return self.name


class ShelfRule(TenantOwnedModel):
    """Where a medicine sits in one store, and when to buy more of it."""

    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name="shelf_rules")
    medicine = models.ForeignKey("masters.Medicine", on_delete=models.CASCADE, related_name="shelf_rules")
    rack = models.CharField(_("rack"), max_length=30, blank=True)
    reorder_level = models.PositiveIntegerField(
        _("reorder at"), default=0, help_text=_("Units. Nought means never warn.")
    )
    reorder_quantity = models.PositiveIntegerField(_("order this many"), default=0, help_text=_("Units."))

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["medicine__brand_name"]
        verbose_name = _("shelf rule")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "store", "medicine"], name="uniq_shelfrule"),
        ]

    def __str__(self):
        return f"{self.medicine} / {self.store}"


# ------------------------------------------------------------------------ stock


class Batch(TenantOwnedModel):
    medicine = models.ForeignKey("masters.Medicine", on_delete=models.PROTECT, related_name="batches")
    batch_no = models.CharField(_("batch"), max_length=40)
    expires_on = models.DateField(_("expires"), help_text=_("The last day it may be used."))
    unit_cost = models.DecimalField(_("cost of one"), max_digits=12, decimal_places=4, default=0)
    sale_price = models.DecimalField(
        _("price of one"), max_digits=10, decimal_places=2, validators=[MinValueValidator(ZERO)]
    )
    supplier = models.ForeignKey(
        Supplier, on_delete=models.PROTECT, null=True, blank=True, related_name="batches"
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["expires_on", "pk"]
        verbose_name = _("batch")
        verbose_name_plural = _("batches")
        indexes = [models.Index(fields=["tenant", "medicine", "expires_on"])]

    def __str__(self):
        return f"{self.medicine} / {self.batch_no}"

    @property
    def is_expired(self):
        return self.expires_on < timezone.localdate()

    @property
    def days_left(self):
        return (self.expires_on - timezone.localdate()).days


class LevelQuerySet(TenantQuerySet):
    def in_stock(self):
        return self.filter(quantity__gt=0)

    def usable(self):
        return self.in_stock().filter(batch__expires_on__gte=timezone.localdate())

    def expired(self):
        return self.in_stock().filter(batch__expires_on__lt=timezone.localdate())

    def first_to_expire(self):
        return self.order_by("batch__expires_on", "batch_id")

    def units(self):
        return self.aggregate(n=Sum("quantity"))["n"] or 0


class StockLevel(TenantOwnedModel):
    """How many of one batch one store holds. Written only by `stock.move`."""

    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="levels")
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="levels")
    quantity = models.PositiveIntegerField(_("units"), default=0)

    objects = TenantManager.from_queryset(LevelQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["batch__expires_on"]
        verbose_name = _("stock level")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "store", "batch"], name="uniq_stocklevel"),
        ]
        permissions = [("adjust_stocklevel", "Can correct and write off stock")]

    def __str__(self):
        return f"{self.batch} @ {self.store}: {self.quantity}"


class MoveKind(models.TextChoices):
    OPENING = "opening", _("Opening stock")
    RECEIPT = "receipt", _("Received")
    SALE = "sale", _("Sold")
    SALE_RETURN = "sale_return", _("Returned by customer")
    SUPPLIER_RETURN = "supp_return", _("Returned to supplier")
    TRANSFER_OUT = "transfer_out", _("Sent to another store")
    TRANSFER_IN = "transfer_in", _("From another store")
    THEATRE = "theatre", _("Used in theatre")
    THEATRE_RETURN = "theatre_back", _("Put back by theatre")
    EXPIRED = "expired", _("Expired, written off")
    DAMAGED = "damaged", _("Damaged, written off")
    COUNT = "count", _("Corrected after a count")


class StockMove(TenantOwnedModel):
    """One line of the stock ledger. Never changed and never deleted."""

    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="moves")
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="moves")
    kind = models.CharField(_("what happened"), max_length=12, choices=MoveKind.choices)
    quantity = models.IntegerField(_("units"), help_text=_("Negative when it left."))
    balance = models.PositiveIntegerField(_("left after"))
    moved_at = models.DateTimeField(_("when"), default=timezone.now)
    reference = models.CharField(_("reference"), max_length=60, blank=True)
    note = models.CharField(_("note"), max_length=200, blank=True)
    moved_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-moved_at", "-pk"]
        verbose_name = _("stock move")
        indexes = [models.Index(fields=["tenant", "batch", "-moved_at"])]

    def __str__(self):
        return f"{self.batch} {self.quantity:+d}"


# ----------------------------------------------------------------------- buying


class OrderStatus(models.TextChoices):
    DRAFT = "draft", _("Draft")
    SENT = "sent", _("Sent")
    PARTLY = "partly", _("Partly received")
    RECEIVED = "received", _("Received")
    CANCELLED = "cancelled", _("Cancelled")


class PurchaseOrder(NumberedModel):
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="orders")
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="orders")
    status = models.CharField(
        _("status"), max_length=10, choices=OrderStatus.choices, default=OrderStatus.DRAFT
    )
    ordered_on = models.DateField(_("ordered"), default=timezone.localdate)
    expected_on = models.DateField(_("expected"), null=True, blank=True)
    note = models.CharField(_("note to the supplier"), max_length=250, blank=True)
    raised_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-ordered_on", "-pk"]
        verbose_name = _("purchase order")
        constraints = [_unique_number("purchaseorder")]

    @property
    def status_class(self):
        return {
            OrderStatus.DRAFT: "badge-muted",
            OrderStatus.SENT: "badge-info",
            OrderStatus.PARTLY: "badge-warning",
            OrderStatus.RECEIVED: "badge-success",
            OrderStatus.CANCELLED: "badge-danger",
        }[self.status]

    @property
    def is_open(self):
        return self.status in (OrderStatus.SENT, OrderStatus.PARTLY)

    @property
    def total(self):
        return money(sum(line.amount for line in self.lines.all()))


class PurchaseOrderLine(TenantOwnedModel):
    order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name="lines")
    medicine = models.ForeignKey("masters.Medicine", on_delete=models.PROTECT, related_name="+")
    packs = models.PositiveIntegerField(_("packs"), validators=[MinValueValidator(1)])
    pack_size = models.PositiveIntegerField(
        _("units in a pack"), default=1, validators=[MinValueValidator(1)]
    )
    pack_cost = models.DecimalField(
        _("cost of a pack"), max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(ZERO)]
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("purchase order line")

    def __str__(self):
        return f"{self.medicine} x {self.packs}"

    @property
    def amount(self):
        return money(self.pack_cost * self.packs)

    @property
    def packs_received(self):
        return sum(line.packs for line in self.received.all())

    @property
    def packs_due(self):
        return max(self.packs - self.packs_received, 0)


class SupplierInvoice(TenantOwnedModel):
    """The supplier's bill. One may cover several deliveries."""

    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="invoices")
    invoice_no = models.CharField(_("their invoice number"), max_length=40)
    invoice_date = models.DateField(_("invoice date"), default=timezone.localdate)
    due_on = models.DateField(_("pay by"))
    amount = models.DecimalField(
        _("amount"), max_digits=14, decimal_places=2, validators=[MinValueValidator(CENT)]
    )
    note = models.CharField(_("note"), max_length=200, blank=True)
    entered_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["due_on", "pk"]
        verbose_name = _("supplier invoice")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "supplier", "invoice_no"], name="uniq_supplierinvoice_no"
            ),
        ]

    def __str__(self):
        return f"{self.supplier} {self.invoice_no}"

    @property
    def paid(self):
        return money(sum(p.amount for p in self.payments.all()))

    @property
    def credited(self):
        return money(sum(r.credit for r in self.returns.all()))

    @property
    def balance(self):
        return money(self.amount - self.paid - self.credited)

    @property
    def is_overdue(self):
        return self.balance > 0 and self.due_on < timezone.localdate()


class SupplierPayment(TenantOwnedModel):
    invoice = models.ForeignKey(SupplierInvoice, on_delete=models.PROTECT, related_name="payments")
    amount = models.DecimalField(
        _("amount"), max_digits=14, decimal_places=2, validators=[MinValueValidator(CENT)]
    )
    mode = models.ForeignKey(
        "masters.PaymentMode", on_delete=models.PROTECT, related_name="+", verbose_name=_("paid by")
    )
    reference = models.CharField(_("cheque or transaction number"), max_length=60, blank=True)
    paid_on = models.DateField(_("paid on"), default=timezone.localdate)
    paid_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["paid_on", "pk"]
        verbose_name = _("payment to a supplier")

    def __str__(self):
        return f"{self.amount} on {self.paid_on}"


class GoodsReceipt(NumberedModel):
    """One delivery, counted in. It puts stock on the shelf the moment it is saved."""

    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="receipts")
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="receipts")
    order = models.ForeignKey(
        PurchaseOrder, on_delete=models.PROTECT, null=True, blank=True, related_name="receipts"
    )
    invoice = models.ForeignKey(
        SupplierInvoice, on_delete=models.SET_NULL, null=True, blank=True, related_name="receipts"
    )
    challan_no = models.CharField(_("delivery note number"), max_length=40, blank=True)
    received_at = models.DateTimeField(_("received"), default=timezone.now)
    note = models.CharField(_("note"), max_length=200, blank=True)
    received_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-received_at", "-pk"]
        verbose_name = _("goods received note")
        constraints = [_unique_number("goodsreceipt")]

    @property
    def total(self):
        return money(sum(line.amount for line in self.lines.all()))


class GoodsReceiptLine(TenantOwnedModel):
    receipt = models.ForeignKey(GoodsReceipt, on_delete=models.CASCADE, related_name="lines")
    order_line = models.ForeignKey(
        PurchaseOrderLine, on_delete=models.PROTECT, null=True, blank=True, related_name="received"
    )
    batch = models.OneToOneField(Batch, on_delete=models.PROTECT, related_name="received_as")
    packs = models.PositiveIntegerField(_("packs"), validators=[MinValueValidator(1)])
    free_packs = models.PositiveIntegerField(
        _("free packs"), default=0, help_text=_("Bonus stock. It brings the cost of each unit down.")
    )
    pack_size = models.PositiveIntegerField(_("units in a pack"), validators=[MinValueValidator(1)])
    pack_cost = models.DecimalField(
        _("cost of a pack"), max_digits=12, decimal_places=2, validators=[MinValueValidator(ZERO)]
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("goods received line")

    def __str__(self):
        return f"{self.batch} x {self.units}"

    @property
    def units(self):
        return (self.packs + self.free_packs) * self.pack_size

    @property
    def amount(self):
        return money(self.pack_cost * self.packs)


class SupplierReturn(NumberedModel):
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="returns")
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="+")
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="supplier_returns")
    quantity = models.PositiveIntegerField(_("units"), validators=[MinValueValidator(1)])
    credit = models.DecimalField(
        _("credit"),
        max_digits=12,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(ZERO)],
        help_text=_("What the supplier takes off the bill."),
    )
    invoice = models.ForeignKey(
        SupplierInvoice, on_delete=models.PROTECT, null=True, blank=True, related_name="returns"
    )
    reason = models.CharField(_("why"), max_length=200)
    returned_at = models.DateTimeField(_("returned"), default=timezone.now)
    returned_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-returned_at", "-pk"]
        verbose_name = _("return to a supplier")
        constraints = [_unique_number("supplierreturn")]


# -------------------------------------------------------------------- transfers


class TransferStatus(models.TextChoices):
    SENT = "sent", _("On its way")
    RECEIVED = "received", _("Received")
    CANCELLED = "cancelled", _("Sent back")


class StockTransfer(NumberedModel):
    """Stock between stores. It leaves one on sending and reaches the other only when
    somebody there says it arrived, so a box lost in the corridor is nobody's stock."""

    from_store = models.ForeignKey(
        Store, on_delete=models.PROTECT, related_name="transfers_out", verbose_name=_("from")
    )
    to_store = models.ForeignKey(
        Store, on_delete=models.PROTECT, related_name="transfers_in", verbose_name=_("to")
    )
    status = models.CharField(
        _("status"), max_length=10, choices=TransferStatus.choices, default=TransferStatus.SENT
    )
    note = models.CharField(_("note"), max_length=200, blank=True)
    sent_at = models.DateTimeField(_("sent"), default=timezone.now)
    sent_by = _user()
    closed_at = models.DateTimeField(_("arrived"), null=True, blank=True)
    closed_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-sent_at", "-pk"]
        verbose_name = _("stock transfer")
        constraints = [_unique_number("stocktransfer")]

    @property
    def status_class(self):
        return {"sent": "badge-warning", "received": "badge-success", "cancelled": "badge-muted"}[self.status]


class StockTransferLine(TenantOwnedModel):
    transfer = models.ForeignKey(StockTransfer, on_delete=models.CASCADE, related_name="lines")
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="+")
    quantity = models.PositiveIntegerField(_("units"), validators=[MinValueValidator(1)])

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("stock transfer line")

    def __str__(self):
        return f"{self.batch} x {self.quantity}"


# ---------------------------------------------------------------------- selling


class Sale(NumberedModel):
    """Medicines over the counter, to a prescription, or to somebody in a bed."""

    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="sales")
    patient = models.ForeignKey(
        "patients.Patient", on_delete=models.PROTECT, null=True, blank=True, related_name="pharmacy_sales"
    )
    customer_name = models.CharField(_("customer"), max_length=120, blank=True)
    customer_phone = models.CharField(_("phone"), max_length=30, blank=True)
    prescription = models.ForeignKey(
        "emr.Prescription", on_delete=models.PROTECT, null=True, blank=True, related_name="sales"
    )
    prescribed_by = models.CharField(_("prescribed by"), max_length=160, blank=True)
    #: Set when it goes on the inpatient bill rather than being paid for here.
    admission = models.ForeignKey(
        "ipd.Admission", on_delete=models.PROTECT, null=True, blank=True, related_name="pharmacy_sales"
    )

    allergy_note = models.CharField(
        _("given despite an allergy"), max_length=200, blank=True, help_text=_("What the doctor said.")
    )

    sold_at = models.DateTimeField(_("sold"), default=timezone.now)
    sold_by = _user()
    subtotal = models.DecimalField(_("subtotal"), max_digits=12, decimal_places=2, default=0)
    discount = models.DecimalField(
        _("discount"), max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(ZERO)]
    )
    discount_reason = models.ForeignKey(
        "masters.DiscountReason", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    total = models.DecimalField(_("total"), max_digits=12, decimal_places=2, default=0)
    mode = models.ForeignKey(
        "masters.PaymentMode", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    reference = models.CharField(_("transaction number"), max_length=60, blank=True)
    tendered = models.DecimalField(_("cash given"), max_digits=12, decimal_places=2, null=True, blank=True)
    vat = models.DecimalField(_("VAT"), max_digits=12, decimal_places=2, default=0)
    #: What rounding added (or, below nought, took off) to make the total a round sum.
    rounding = models.DecimalField(_("rounding"), max_digits=6, decimal_places=2, default=0)
    #: The register (counter shift) it was rung up on, when it was rung up on one.
    shift = models.ForeignKey(
        "billing.CashShift", on_delete=models.PROTECT, null=True, blank=True, related_name="pharmacy_sales"
    )
    #: The person at the till said they saw the prescription.
    rx_seen = models.BooleanField(_("prescription seen"), default=False)
    #: A shop customer: their usual discount, their account and their points.
    customer = models.ForeignKey(
        "pharmacy.Customer", on_delete=models.PROTECT, null=True, blank=True, related_name="sales"
    )
    #: Left on the customer's account, to be paid later.
    due = models.DecimalField(_("left on account"), max_digits=12, decimal_places=2, default=0)
    points_used = models.PositiveIntegerField(_("points spent"), default=0)
    #: What the points spent paid of the total.
    points_paid = models.DecimalField(_("paid with points"), max_digits=12, decimal_places=2, default=0)
    points_earned = models.PositiveIntegerField(_("points earned"), default=0)
    #: The till's own id for the sale. A till that sends a sale twice (the answer was lost,
    #: or it was sold without internet and sent later) gets the first one back.
    client_ref = models.CharField(max_length=40, blank=True, editable=False)
    sold_offline = models.BooleanField(_("sold without internet"), default=False)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-sold_at", "-pk"]
        verbose_name = _("pharmacy sale")
        constraints = [
            _unique_number("sale"),
            models.UniqueConstraint(
                fields=["tenant", "client_ref"], condition=Q(client_ref__gt=""), name="uniq_sale_client_ref"
            ),
        ]
        indexes = [models.Index(fields=["tenant", "-sold_at"])]
        permissions = [
            ("approve_sale", "Can approve a pharmacy discount"),
            ("report_sale", "Can see the pharmacy day book and margins"),
        ]

    @property
    def on_account(self):
        """Taken by a registered patient to be paid for with the rest of their bill."""
        return self.admission_id is None and self.mode is not None and self.mode.kind == "credit"

    @property
    def buyer(self):
        if self.patient_id:
            return self.patient.full_name
        return self.customer_name or str(_("Counter customer"))

    @property
    def change(self):
        """Cash given back. Paid in parts, it is the cash given less the cash part."""
        if self.tendered is None:
            return None
        cash = next((part.amount for part in self.payments.all() if part.mode.kind == "cash"), None)
        return money(self.tendered - (self.total if cash is None else cash))

    @property
    def refunded(self):
        return money(sum(r.refund for r in self.returns.all()))


class SaleLine(TenantOwnedModel):
    """One batch of one medicine. A box that runs out mid-sale makes two lines."""

    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="lines")
    medicine = models.ForeignKey("masters.Medicine", on_delete=models.PROTECT, related_name="sale_lines")
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="sale_lines")
    prescription_item = models.ForeignKey(
        "emr.PrescriptionItem", on_delete=models.PROTECT, null=True, blank=True, related_name="dispensed"
    )
    quantity = models.PositiveIntegerField(_("units"), validators=[MinValueValidator(1)])
    #: How it was asked for. The quantity is always in pieces: a strip of ten is ten.
    sold_as = models.CharField(_("sold as"), max_length=6, choices=PackUnit.choices, default=PackUnit.PIECE)
    unit_price = models.DecimalField(_("price"), max_digits=10, decimal_places=2)
    #: Copied, so a margin report on last year does not move when the cost does.
    unit_cost = models.DecimalField(_("cost"), max_digits=12, decimal_places=4, default=0)
    #: Taken off this line before the amount. The amount is what was charged for it.
    discount = models.DecimalField(_("discount"), max_digits=12, decimal_places=2, default=0)
    amount = models.DecimalField(_("amount"), max_digits=12, decimal_places=2)
    #: The offer that gave the discount, when one did.
    promotion = models.ForeignKey(
        "pharmacy.Promotion", on_delete=models.PROTECT, null=True, blank=True, related_name="lines"
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("pharmacy sale line")

    def __str__(self):
        return f"{self.medicine} x {self.quantity}"

    @property
    def packs(self):
        """ "2 strips", when it was sold by the strip or the box; nothing for pieces."""
        size = {PackUnit.STRIP: self.medicine.strip_size, PackUnit.BOX: self.medicine.units_per_pack}.get(
            self.sold_as
        )
        if not size:
            return ""
        count = self.quantity // size
        if self.sold_as == PackUnit.STRIP:
            return ngettext("%(n)d strip", "%(n)d strips", count) % {"n": count}
        return ngettext("%(n)d box", "%(n)d boxes", count) % {"n": count}

    @property
    def returned(self):
        return sum(line.quantity for line in self.returns.all())

    @property
    def returnable(self):
        return self.quantity - self.returned


class SalePayment(TenantOwnedModel):
    """One way a sale was paid. Half in cash and half by bKash is two of these.

    The cash one is what stayed in the drawer: the change has already been given back.
    """

    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="payments")
    mode = models.ForeignKey(
        "masters.PaymentMode", on_delete=models.PROTECT, related_name="+", verbose_name=_("paid by")
    )
    amount = models.DecimalField(
        _("amount"), max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    reference = models.CharField(_("transaction number"), max_length=60, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("part of a pharmacy payment")

    def __str__(self):
        return f"{self.mode} {self.amount}"


class HeldCart(TenantOwnedModel):
    """A basket put aside at the till while the customer fetches their prescription."""

    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name="held_carts")
    held_by = _user()
    label = models.CharField(_("for"), max_length=80, blank=True)
    #: The till's own lines, as it sent them: [{medicine, quantity, sold_as, batch, discount}].
    lines = models.JSONField(_("lines"), default=list)
    held_at = models.DateTimeField(_("held"), default=timezone.now)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-held_at", "-pk"]
        verbose_name = _("basket put aside")

    def __str__(self):
        return self.label or str(_("Basket"))


class SaleReturn(NumberedModel):
    sale = models.ForeignKey(Sale, on_delete=models.PROTECT, related_name="returns")
    reason = models.CharField(_("why"), max_length=200)
    refund = models.DecimalField(_("refund"), max_digits=12, decimal_places=2, default=0)
    mode = models.ForeignKey(
        "masters.PaymentMode", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    #: The sale was on a bill already issued, so this came off it as a credit note.
    credited_to_bill = models.BooleanField(default=False)
    #: Of the refund, what came off the customer's account instead of going back as money.
    to_account = models.DecimalField(_("off their account"), max_digits=12, decimal_places=2, default=0)
    #: Points earned on what came back, taken off them again; and points spent, given back.
    points_taken = models.PositiveIntegerField(default=0)
    points_given = models.PositiveIntegerField(default=0)
    #: What the points given back were worth. The refund is only what went back as money.
    points_value = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    returned_at = models.DateTimeField(_("returned"), default=timezone.now)
    returned_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-returned_at", "-pk"]
        verbose_name = _("return from a customer")
        constraints = [_unique_number("salereturn")]


class SaleReturnLine(TenantOwnedModel):
    sale_return = models.ForeignKey(SaleReturn, on_delete=models.CASCADE, related_name="lines")
    line = models.ForeignKey(SaleLine, on_delete=models.PROTECT, related_name="returns")
    quantity = models.PositiveIntegerField(_("units"), validators=[MinValueValidator(1)])
    amount = models.DecimalField(_("refund"), max_digits=12, decimal_places=2)
    restocked = models.BooleanField(
        _("back on the shelf"), default=False, help_text=_("Only if it was sealed and kept properly.")
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("return line")

    def __str__(self):
        return f"{self.line} back {self.quantity}"


# -------------------------------------------------------------------- customers (M3)


class Customer(TenantOwnedModel):
    """Somebody who buys here often: a patient, or a shop customer who is not one.

    A walk-in is nobody; a customer has an account (what they owe), a usual discount and
    loyalty points.
    """

    name = models.CharField(_("name"), max_length=120)
    phone = models.CharField(_("phone"), max_length=30, blank=True)
    address = models.CharField(_("address"), max_length=250, blank=True)
    patient = models.ForeignKey(
        "patients.Patient",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pharmacy_customers",
        verbose_name=_("patient"),
        help_text=_("When they are also a patient here, so the till checks their allergies."),
    )
    credit_limit = models.DecimalField(
        _("credit limit"),
        max_digits=12,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(ZERO)],
        help_text=_("The most they may owe. Nought: they always pay at once."),
    )
    discount_percent = models.DecimalField(
        _("usual discount %"),
        max_digits=5,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(ZERO), MaxValueValidator(100)],
        help_text=_("Given at the till without asking why."),
    )
    points = models.PositiveIntegerField(_("points"), default=0)
    opening_due = models.DecimalField(
        _("owed when they started"),
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text=_("What they owed the shop before it used this system."),
    )
    note = models.CharField(_("note"), max_length=250, blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name", "pk"]
        verbose_name = _("customer")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "phone"], condition=Q(phone__gt=""), name="uniq_customer_phone_per_tenant"
            )
        ]

    def __str__(self):
        return f"{self.name} ({self.phone})" if self.phone else self.name

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("pharmacy:customer", args=[self.pk])

    @property
    def balance(self):
        """What they owe now. Below nought, they are in credit."""
        due = self.sales.aggregate(n=Sum("due"))["n"] or ZERO
        paid = self.payments.aggregate(n=Sum("amount"))["n"] or ZERO
        back = SaleReturn.objects.filter(sale__customer=self).aggregate(n=Sum("to_account"))["n"] or ZERO
        return money(self.opening_due + due - paid - back)

    @property
    def room(self):
        """How much more they may take on account."""
        return max(money(self.credit_limit - self.balance), ZERO)


class CustomerPayment(NumberedModel):
    """Money a customer brought in against what they owe. It goes in the drawer."""

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="payments")
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="+")
    amount = models.DecimalField(
        _("amount"), max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    mode = models.ForeignKey("masters.PaymentMode", on_delete=models.PROTECT, related_name="+")
    reference = models.CharField(_("transaction number"), max_length=60, blank=True)
    note = models.CharField(_("note"), max_length=200, blank=True)
    shift = models.ForeignKey(
        "billing.CashShift", on_delete=models.PROTECT, null=True, blank=True, related_name="due_payments"
    )
    received_at = models.DateTimeField(_("received"), default=timezone.now)
    received_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-received_at", "-pk"]
        verbose_name = _("payment from a customer")
        constraints = [_unique_number("customerpayment")]

    def __str__(self):
        return self.number


class PromotionQuerySet(ActiveQuerySet):
    def running(self, day=None):
        day = day or timezone.localdate()
        return self.active().filter(starts_on__lte=day).filter(Q(ends_on__isnull=True) | Q(ends_on__gte=day))


class Promotion(TenantOwnedModel):
    """A per-cent off, for a while: on some medicines, a category, or everything."""

    name = models.CharField(_("name"), max_length=100)
    percent = models.DecimalField(
        _("per cent off"),
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.5")), MaxValueValidator(100)],
    )
    starts_on = models.DateField(_("from"), default=timezone.localdate)
    ends_on = models.DateField(_("until"), null=True, blank=True, help_text=_("Empty: until it is stopped."))
    medicines = models.ManyToManyField(
        "masters.Medicine", blank=True, related_name="promotions", verbose_name=_("medicines")
    )
    category = models.ForeignKey(
        "masters.MedicineCategory",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("category"),
        help_text=_("Leave the medicines and the category empty for everything."),
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(PromotionQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-starts_on", "name"]
        verbose_name = _("promotion")

    def __str__(self):
        return f"{self.name} ({self.percent.normalize():f}%)"

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("pharmacy:promotion_edit", args=[self.pk])


class Quotation(NumberedModel):
    """What a basket would cost, printed for a customer who will come back for it.

    Kept as the till's own lines. Rung up later, it is priced as the shelves are then.
    """

    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="quotations")
    customer = models.ForeignKey(
        Customer, on_delete=models.PROTECT, null=True, blank=True, related_name="quotations"
    )
    customer_name = models.CharField(_("for"), max_length=120, blank=True)
    customer_phone = models.CharField(_("phone"), max_length=30, blank=True)
    lines = models.JSONField(_("lines"), default=list)
    total = models.DecimalField(_("total"), max_digits=12, decimal_places=2, default=0)
    valid_until = models.DateField(_("valid until"))
    sale = models.OneToOneField(
        Sale, on_delete=models.SET_NULL, null=True, blank=True, related_name="quotation"
    )
    made_at = models.DateTimeField(_("made"), default=timezone.now)
    made_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-made_at", "-pk"]
        verbose_name = _("quotation")
        constraints = [_unique_number("quotation")]

    def __str__(self):
        return self.number

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("pharmacy:quotation", args=[self.pk])

    @property
    def is_expired(self):
        return self.sale_id is None and self.valid_until < timezone.localdate()

    @property
    def state(self):
        if self.sale_id:
            return _("Sold")
        return _("Expired") if self.is_expired else _("Open")

    @property
    def buyer(self):
        return str(self.customer) if self.customer_id else self.customer_name


# ------------------------------------------------------------------ shelf work (M4)


class CountStatus(models.TextChoices):
    COUNTING = "counting", _("Being counted")
    POSTED = "posted", _("Posted")
    CANCELLED = "cancelled", _("Cancelled")


class StockCount(NumberedModel):
    """A count of a whole shelf, or of one rack: what was there against what the books say.

    What the books said is taken when the count starts. Posting moves each batch by
    what was counted less that, so a sale made while people counted is not undone.
    """

    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="counts")
    rack = models.CharField(_("rack"), max_length=30, blank=True, help_text=_("Empty: the whole store."))
    status = models.CharField(
        _("state"), max_length=10, choices=CountStatus.choices, default=CountStatus.COUNTING
    )
    note = models.CharField(_("note"), max_length=200, blank=True)
    started_at = models.DateTimeField(_("started"), default=timezone.now)
    started_by = _user()
    posted_at = models.DateTimeField(_("posted"), null=True, blank=True)
    posted_by = _user()
    found_value = models.DecimalField(_("found, at cost"), max_digits=12, decimal_places=2, default=0)
    missing_value = models.DecimalField(_("missing, at cost"), max_digits=12, decimal_places=2, default=0)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-started_at", "-pk"]
        verbose_name = _("stock count")
        constraints = [_unique_number("pharmacycount")]

    def __str__(self):
        return self.number

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("pharmacy:count", args=[self.pk])


class StockCountLine(TenantOwnedModel):
    count = models.ForeignKey(StockCount, on_delete=models.CASCADE, related_name="lines")
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="+")
    expected = models.PositiveIntegerField(_("the books say"))
    counted = models.PositiveIntegerField(_("counted"), null=True, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["batch__medicine__brand_name", "batch__expires_on", "pk"]
        verbose_name = _("stock count line")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "count", "batch"], name="uniq_batch_per_count")
        ]

    def __str__(self):
        return f"{self.batch}: {self.counted}"

    @property
    def difference(self):
        return None if self.counted is None else self.counted - self.expected

    @property
    def value(self):
        """The difference at cost: found above nought, missing below."""
        if not self.difference:
            return ZERO
        return money(self.difference * self.batch.unit_cost)


class RequestStatus(models.TextChoices):
    OPEN = "open", _("Waiting")
    SENT = "sent", _("Sent")
    REFUSED = "refused", _("Refused")
    CANCELLED = "cancelled", _("Cancelled")


class TransferRequest(NumberedModel):
    """One store asking another for stock. The other answers by sending it, or not."""

    wanted_at = models.ForeignKey(
        Store, on_delete=models.PROTECT, related_name="requests_made", verbose_name=_("wanted at")
    )
    asked_of = models.ForeignKey(
        Store, on_delete=models.PROTECT, related_name="requests_received", verbose_name=_("asked of")
    )
    status = models.CharField(
        _("state"), max_length=10, choices=RequestStatus.choices, default=RequestStatus.OPEN
    )
    note = models.CharField(_("note"), max_length=200, blank=True)
    asked_at = models.DateTimeField(_("asked"), default=timezone.now)
    asked_by = _user()
    answered_at = models.DateTimeField(_("answered"), null=True, blank=True)
    answered_by = _user()
    answer = models.CharField(_("answer"), max_length=200, blank=True)
    transfer = models.OneToOneField(
        StockTransfer, on_delete=models.SET_NULL, null=True, blank=True, related_name="request"
    )

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-asked_at", "-pk"]
        verbose_name = _("stock request")
        constraints = [_unique_number("transferrequest")]

    def __str__(self):
        return self.number

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse("pharmacy:request", args=[self.pk])


class TransferRequestLine(TenantOwnedModel):
    request = models.ForeignKey(TransferRequest, on_delete=models.CASCADE, related_name="lines")
    medicine = models.ForeignKey("masters.Medicine", on_delete=models.PROTECT, related_name="+")
    units = models.PositiveIntegerField(_("units"), validators=[MinValueValidator(1)])
    sent = models.PositiveIntegerField(_("sent"), default=0)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("stock request line")

    def __str__(self):
        return f"{self.medicine} x {self.units}"
