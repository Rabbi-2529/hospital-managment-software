"""Everything a hospital buys that is not a medicine, and everything it owns.

Two halves that share suppliers and little else:

* **Stock**: gloves, paper, bedsheets. Counted, handed out, used up. Every change is an
  `ItemMove`; `ItemLevel` is the running total, and only `stock.py` writes either.
* **Assets**: the monitor, the ambulance, the generator. Each is one row with a tag on
  it, and what matters is where it is, whether it works and what it is still worth.

Medicines stay in `apps.pharmacy`, where batches and expiry decide what may be given.
Suppliers are shared with it: the firm that sells syringes often sells saline too.
"""

from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TenantManager, TenantOwnedModel, TenantQuerySet

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
#: Warn this long before a warranty or a service contract runs out.
ENDING_SOON_DAYS = 45


def money(value):
    return Decimal(value or 0).quantize(CENT)


def _user(**kwargs):
    return models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+", **kwargs
    )


def _amount(label, **kwargs):
    kwargs.setdefault("validators", [MinValueValidator(ZERO)])
    return models.DecimalField(label, max_digits=14, decimal_places=2, **kwargs)


class ActiveQuerySet(TenantQuerySet):
    def active(self):
        return self.filter(is_active=True)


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


# ------------------------------------------------------------------------ lists


class ItemCategory(TenantOwnedModel):
    name = models.CharField(_("name"), max_length=80)
    code = models.CharField(_("code"), max_length=15)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("item category")
        verbose_name_plural = _("item categories")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_itemcategory_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class Storeroom(TenantOwnedModel):
    """Where general goods are kept. Medicines have their own stores in the pharmacy."""

    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="storerooms")
    name = models.CharField(_("name"), max_length=80)
    code = models.CharField(_("code"), max_length=15)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("storeroom")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_storeroom_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class Item(TenantOwnedModel):
    """Counted in the unit it is handed out in: a pair of gloves, a ream, a bottle."""

    category = models.ForeignKey(ItemCategory, on_delete=models.PROTECT, related_name="items")
    name = models.CharField(_("name"), max_length=120)
    code = models.CharField(_("code"), max_length=30)
    unit = models.ForeignKey(
        "masters.Unit",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text=_("What one of them is when it is handed out. Stock is counted in this."),
    )
    barcode = models.CharField(
        _("barcode"), max_length=40, blank=True, help_text=_("From the pack. Blank prints the code instead.")
    )
    note = models.CharField(_("note"), max_length=200, blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("item")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_item_code_per_tenant"),
            models.UniqueConstraint(
                fields=["tenant", "barcode"], condition=Q(barcode__gt=""), name="uniq_item_barcode_per_tenant"
            ),
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        self.code = (self.code or "").strip().upper()
        super().save(*args, **kwargs)

    @property
    def scan_code(self):
        return self.barcode or self.code


# ------------------------------------------------------------------------ stock


class LevelQuerySet(TenantQuerySet):
    def low(self):
        return self.filter(item__is_active=True, min_level__gt=0, quantity__lte=F("min_level"))


class ItemLevel(TenantOwnedModel):
    """How many are in one storeroom, what they cost on average, and when to buy more."""

    store = models.ForeignKey(Storeroom, on_delete=models.PROTECT, related_name="levels")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="levels")
    quantity = models.PositiveIntegerField(_("in stock"), default=0)
    #: The average cost of what is on the shelf. Goods that are all alike have no
    #: batches to tell apart, so each delivery moves the average instead.
    unit_cost = models.DecimalField(_("average cost"), max_digits=14, decimal_places=4, default=0)
    min_level = models.PositiveIntegerField(
        _("minimum"), default=0, help_text=_("Warn when stock falls to this. 0 is no warning.")
    )
    location = models.CharField(_("shelf"), max_length=40, blank=True)

    objects = TenantManager.from_queryset(LevelQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["item__name"]
        verbose_name = _("stock of an item")
        verbose_name_plural = _("stock of items")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "store", "item"], name="uniq_itemlevel_per_store"),
        ]
        permissions = [("adjust_itemlevel", "Can correct the stock of an item")]

    def __str__(self):
        return f"{self.item}: {self.quantity} in {self.store}"

    @property
    def is_low(self):
        return bool(self.min_level) and self.quantity <= self.min_level

    @property
    def value(self):
        return money(self.unit_cost * self.quantity)


class ItemMoveKind(models.TextChoices):
    OPENING = "opening", _("Opening stock")
    RECEIVED = "received", _("Delivery")
    ISSUED = "issued", _("Given out")
    RETURNED = "returned", _("Handed back")
    DAMAGED = "damaged", _("Damaged")
    EXPIRED = "expired", _("Out of date")
    LOST = "lost", _("Missing")
    TO_SUPPLIER = "to_supplier", _("Sent back to the supplier")
    SENT = "sent", _("Sent to another storeroom")
    ARRIVED = "arrived", _("From another storeroom")
    COUNTED = "counted", _("Stock count")


class ItemMove(TenantOwnedModel):
    """One line of the ledger. Never edited and never deleted."""

    store = models.ForeignKey(Storeroom, on_delete=models.PROTECT, related_name="moves")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="moves")
    kind = models.CharField(_("what"), max_length=12, choices=ItemMoveKind.choices)
    #: Above nought coming in, below nought going out.
    quantity = models.IntegerField(_("units"))
    balance = models.PositiveIntegerField(_("left"))
    unit_cost = models.DecimalField(_("cost of one"), max_digits=14, decimal_places=4, default=0)
    department = models.ForeignKey(
        "masters.Department", on_delete=models.PROTECT, null=True, blank=True, related_name="item_moves"
    )
    reference = models.CharField(_("reference"), max_length=60, blank=True)
    note = models.CharField(_("note"), max_length=200, blank=True)
    moved_at = models.DateTimeField(_("when"), default=timezone.now)
    moved_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-moved_at", "-pk"]
        verbose_name = _("stock movement of an item")
        indexes = [models.Index(fields=["tenant", "store", "item", "-moved_at"])]

    def __str__(self):
        return f"{self.item} {self.quantity:+d}"

    @property
    def value(self):
        return money(self.unit_cost * abs(self.quantity))


class ItemReceipt(NumberedModel):
    """One delivery from a supplier, counted in."""

    store = models.ForeignKey(Storeroom, on_delete=models.PROTECT, related_name="receipts")
    supplier = models.ForeignKey(
        "pharmacy.Supplier", on_delete=models.PROTECT, null=True, blank=True, related_name="item_receipts"
    )
    challan_no = models.CharField(_("delivery note or invoice number"), max_length=40, blank=True)
    received_at = models.DateTimeField(_("received"), default=timezone.now)
    note = models.CharField(_("note"), max_length=200, blank=True)
    received_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-received_at", "-pk"]
        verbose_name = _("delivery of items")
        verbose_name_plural = _("deliveries of items")
        constraints = [_unique_number("itemreceipt")]

    @property
    def total(self):
        return money(sum(line.amount for line in self.lines.all()))


class ItemReceiptLine(TenantOwnedModel):
    receipt = models.ForeignKey(ItemReceipt, on_delete=models.CASCADE, related_name="lines")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="+")
    quantity = models.PositiveIntegerField(_("units"), validators=[MinValueValidator(1)])
    amount = _amount(_("cost of the line"), help_text=_("What the supplier charges for all of them."))

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("delivery line")

    def __str__(self):
        return f"{self.item} x {self.quantity}"


# ----------------------------------------------------------------- requisitions


class RequisitionStatus(models.TextChoices):
    ASKED = "asked", _("Waiting for approval")
    APPROVED = "approved", _("To be given out")
    PART = "part", _("Partly given out")
    CLOSED = "closed", _("Given out")
    REFUSED = "refused", _("Refused")
    CANCELLED = "cancelled", _("Withdrawn")


class RequisitionQuerySet(TenantQuerySet):
    def to_approve(self):
        return self.filter(status=RequisitionStatus.ASKED)

    def to_issue(self):
        return self.filter(status__in=[RequisitionStatus.APPROVED, RequisitionStatus.PART])


class Requisition(NumberedModel):
    """A department asks, somebody else agrees, and the store hands it over."""

    store = models.ForeignKey(Storeroom, on_delete=models.PROTECT, related_name="requisitions")
    department = models.ForeignKey(
        "masters.Department", on_delete=models.PROTECT, related_name="requisitions"
    )
    status = models.CharField(
        _("status"), max_length=10, choices=RequisitionStatus.choices, default=RequisitionStatus.ASKED
    )
    needed_by = models.DateField(_("needed by"), null=True, blank=True)
    reason = models.CharField(_("what it is for"), max_length=200, blank=True)
    asked_at = models.DateTimeField(_("asked"), default=timezone.now)
    asked_by = _user()
    decided_at = models.DateTimeField(_("decided"), null=True, blank=True)
    decided_by = _user()
    decision_note = models.CharField(_("note"), max_length=200, blank=True)

    objects = TenantManager.from_queryset(RequisitionQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-asked_at", "-pk"]
        verbose_name = _("requisition")
        constraints = [_unique_number("requisition")]
        indexes = [models.Index(fields=["tenant", "status", "-asked_at"])]
        permissions = [
            ("approve_requisition", "Can approve or refuse a requisition"),
            ("issue_requisition", "Can hand out what was approved"),
        ]

    def get_absolute_url(self):
        return reverse("inventory:requisition", kwargs={"pk": self.pk})

    @property
    def status_class(self):
        return {
            RequisitionStatus.ASKED: "badge-warning",
            RequisitionStatus.APPROVED: "badge-info",
            RequisitionStatus.PART: "badge-info",
            RequisitionStatus.CLOSED: "badge-success",
        }.get(self.status, "badge-muted")

    @property
    def can_issue(self):
        return self.status in (RequisitionStatus.APPROVED, RequisitionStatus.PART)


class RequisitionLine(TenantOwnedModel):
    requisition = models.ForeignKey(Requisition, on_delete=models.CASCADE, related_name="lines")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="+")
    asked = models.PositiveIntegerField(_("asked for"), validators=[MinValueValidator(1)])
    approved = models.PositiveIntegerField(_("approved"), default=0)
    issued = models.PositiveIntegerField(_("given out"), default=0)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("requisition line")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "requisition", "item"], name="uniq_requisition_item"),
            models.CheckConstraint(
                condition=Q(issued__lte=F("approved")), name="requisition_issued_within_approved"
            ),
        ]

    def __str__(self):
        return f"{self.item} x {self.asked}"

    @property
    def outstanding(self):
        return self.approved - self.issued


class ItemIssue(NumberedModel):
    """One handover against a requisition. There can be several, if stock runs short."""

    requisition = models.ForeignKey(Requisition, on_delete=models.PROTECT, related_name="issues")
    received_by_name = models.CharField(_("collected by"), max_length=120)
    issued_at = models.DateTimeField(_("given out"), default=timezone.now)
    issued_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-issued_at", "-pk"]
        verbose_name = _("issue note")
        constraints = [_unique_number("itemissue")]

    @property
    def total(self):
        return money(sum(line.value for line in self.lines.all()))


class ItemIssueLine(TenantOwnedModel):
    issue = models.ForeignKey(ItemIssue, on_delete=models.CASCADE, related_name="lines")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="+")
    quantity = models.PositiveIntegerField(_("units"), validators=[MinValueValidator(1)])
    unit_cost = models.DecimalField(_("cost of one"), max_digits=14, decimal_places=4, default=0)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["pk"]
        verbose_name = _("issue note line")

    def __str__(self):
        return f"{self.item} x {self.quantity}"

    @property
    def value(self):
        return money(self.unit_cost * self.quantity)


# ------------------------------------------------------------------ stock counts


class CountStatus(models.TextChoices):
    OPEN = "open", _("Being counted")
    CLOSED = "closed", _("Closed")
    CANCELLED = "cancelled", _("Abandoned")


class StockCount(NumberedModel):
    """Somebody goes round with a list and writes down what is really there.

    The book figure is kept from the moment each item was counted, not from when the
    count began or ended, so things handed out in between do not look like losses.
    """

    store = models.ForeignKey(Storeroom, on_delete=models.PROTECT, related_name="counts")
    category = models.ForeignKey(
        ItemCategory,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text=_("Blank counts everything in the store."),
    )
    status = models.CharField(
        _("status"), max_length=10, choices=CountStatus.choices, default=CountStatus.OPEN
    )
    note = models.CharField(_("note"), max_length=200, blank=True)
    started_at = models.DateTimeField(_("started"), default=timezone.now)
    started_by = _user()
    closed_at = models.DateTimeField(_("closed"), null=True, blank=True)
    closed_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-started_at", "-pk"]
        verbose_name = _("stock count")
        constraints = [
            _unique_number("stockcount"),
            models.UniqueConstraint(
                fields=["tenant", "store"], condition=Q(status="open"), name="uniq_open_count_per_store"
            ),
        ]
        permissions = [("close_stockcount", "Can accept a stock count and correct the stock")]

    @property
    def status_class(self):
        return {"open": "badge-warning", "closed": "badge-success"}.get(self.status, "badge-muted")


class StockCountLine(TenantOwnedModel):
    count = models.ForeignKey(StockCount, on_delete=models.CASCADE, related_name="lines")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="+")
    counted = models.PositiveIntegerField(_("counted"), null=True, blank=True)
    book = models.PositiveIntegerField(_("book"), null=True, blank=True)
    unit_cost = models.DecimalField(_("cost of one"), max_digits=14, decimal_places=4, default=0)
    reason = models.CharField(_("why it differs"), max_length=200, blank=True)
    counted_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["item__name"]
        verbose_name = _("stock count line")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "count", "item"], name="uniq_countline_item"),
        ]

    def __str__(self):
        return f"{self.item}: {self.counted}"

    @property
    def variance(self):
        return None if self.counted is None else self.counted - self.book

    @property
    def variance_value(self):
        return None if self.variance is None else money(self.unit_cost * self.variance)


# ----------------------------------------------------------------------- assets


class Depreciation(models.TextChoices):
    STRAIGHT = "straight", _("The same amount each year")
    REDUCING = "reducing", _("A share of what is left each year")
    NONE = "none", _("Keeps its value")


class AssetCategory(TenantOwnedModel):
    """What kind of thing it is, and how things of that kind usually lose value."""

    name = models.CharField(_("name"), max_length=80)
    code = models.CharField(_("code"), max_length=15)
    method = models.CharField(
        _("loses value by"), max_length=10, choices=Depreciation.choices, default=Depreciation.STRAIGHT
    )
    life_years = models.PositiveSmallIntegerField(
        _("useful life (years)"), default=5, validators=[MinValueValidator(1), MaxValueValidator(100)]
    )
    rate = models.DecimalField(
        _("share lost each year (%)"),
        max_digits=5,
        decimal_places=2,
        default=20,
        validators=[MinValueValidator(ZERO), MaxValueValidator(Decimal("100"))],
        help_text=_("Only used for a share of what is left."),
    )
    service_every_months = models.PositiveSmallIntegerField(
        _("service every (months)"), default=0, help_text=_("0 if it needs no regular service.")
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("asset category")
        verbose_name_plural = _("asset categories")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_assetcategory_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class AssetStatus(models.TextChoices):
    IN_USE = "in_use", _("In use")
    SPARE = "spare", _("In store")
    BROKEN = "broken", _("Out of order")
    GONE = "gone", _("Disposed of")


class AssetQuerySet(TenantQuerySet):
    def held(self):
        return self.exclude(status=AssetStatus.GONE)


class Asset(NumberedModel):
    """One thing the hospital owns, with a tag on it. `number` is the tag."""

    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="assets")
    category = models.ForeignKey(AssetCategory, on_delete=models.PROTECT, related_name="assets")
    name = models.CharField(_("what it is"), max_length=120)
    make = models.CharField(_("make and model"), max_length=120, blank=True)
    serial_no = models.CharField(_("serial number"), max_length=80, blank=True)
    status = models.CharField(
        _("state"), max_length=10, choices=AssetStatus.choices, default=AssetStatus.IN_USE
    )
    department = models.ForeignKey(
        "masters.Department", on_delete=models.PROTECT, null=True, blank=True, related_name="assets"
    )
    place = models.CharField(_("where it is"), max_length=80, blank=True, help_text=_("Room 204, ICU bay 3."))

    supplier = models.ForeignKey(
        "pharmacy.Supplier", on_delete=models.PROTECT, null=True, blank=True, related_name="assets"
    )
    invoice_no = models.CharField(_("invoice number"), max_length=40, blank=True)
    bought_on = models.DateField(_("bought on"), default=timezone.localdate)
    cost = _amount(_("cost"), default=0)
    salvage = _amount(_("worth at the end"), default=0, help_text=_("What it will still fetch as scrap."))
    method = models.CharField(
        _("loses value by"), max_length=10, choices=Depreciation.choices, default=Depreciation.STRAIGHT
    )
    life_years = models.PositiveSmallIntegerField(
        _("useful life (years)"), default=5, validators=[MinValueValidator(1), MaxValueValidator(100)]
    )
    rate = models.DecimalField(
        _("share lost each year (%)"),
        max_digits=5,
        decimal_places=2,
        default=20,
        validators=[MinValueValidator(ZERO), MaxValueValidator(Decimal("100"))],
    )
    warranty_until = models.DateField(_("warranty until"), null=True, blank=True)
    service_due_on = models.DateField(_("next service due"), null=True, blank=True)
    note = models.CharField(_("note"), max_length=250, blank=True)
    added_by = _user()

    gone_on = models.DateField(_("disposed of on"), null=True, blank=True)
    gone_how = models.CharField(_("how and why"), max_length=200, blank=True)
    gone_for = _amount(_("sold for"), default=0)
    gone_by = _user()

    objects = TenantManager.from_queryset(AssetQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name", "number"]
        verbose_name = _("asset")
        constraints = [_unique_number("asset")]
        indexes = [models.Index(fields=["tenant", "status"])]
        permissions = [("dispose_asset", "Can dispose of an asset")]

    def __str__(self):
        return f"{self.name} ({self.number})"

    def get_absolute_url(self):
        return reverse("inventory:asset", kwargs={"pk": self.pk})

    @property
    def status_class(self):
        return {
            AssetStatus.IN_USE: "badge-success",
            AssetStatus.SPARE: "badge-info",
            AssetStatus.BROKEN: "badge-danger",
        }.get(self.status, "badge-muted")

    @property
    def under_warranty(self):
        return bool(self.warranty_until and self.warranty_until >= timezone.localdate())


class AssetMove(TenantOwnedModel):
    """Where it was, and where it went. What finds a missing pump."""

    asset = models.ForeignKey(Asset, on_delete=models.CASCADE, related_name="moves")
    department = models.ForeignKey(
        "masters.Department", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    place = models.CharField(_("where"), max_length=80, blank=True)
    note = models.CharField(_("note"), max_length=200, blank=True)
    moved_at = models.DateTimeField(_("when"), default=timezone.now)
    moved_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-moved_at", "-pk"]
        verbose_name = _("asset move")

    def __str__(self):
        return f"{self.asset} to {self.department or self.place}"


class ServiceContract(TenantOwnedModel):
    """An AMC: somebody is paid by the year to keep a machine, or several, working."""

    supplier = models.ForeignKey("pharmacy.Supplier", on_delete=models.PROTECT, related_name="contracts")
    assets = models.ManyToManyField(Asset, related_name="contracts", verbose_name=_("covers"))
    contract_no = models.CharField(_("contract number"), max_length=60, blank=True)
    starts_on = models.DateField(_("from"))
    ends_on = models.DateField(_("until"))
    cost = _amount(_("cost"), default=0)
    includes_parts = models.BooleanField(_("parts are included"), default=False)
    visits = models.PositiveSmallIntegerField(_("visits a year"), default=0)
    phone = models.CharField(_("number to ring"), max_length=30, blank=True)
    note = models.CharField(_("note"), max_length=250, blank=True)
    added_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["ends_on"]
        verbose_name = _("service contract")

    def __str__(self):
        return f"{self.supplier}, until {self.ends_on:%d %b %Y}"

    @property
    def is_running(self):
        return self.starts_on <= timezone.localdate() <= self.ends_on


class JobKind(models.TextChoices):
    BREAKDOWN = "breakdown", _("Breakdown")
    SERVICE = "service", _("Regular service")
    CALIBRATION = "calibration", _("Calibration")


class MaintenanceJob(TenantOwnedModel):
    """One thing that went wrong, or one service, from reported to done."""

    asset = models.ForeignKey(Asset, on_delete=models.CASCADE, related_name="jobs")
    kind = models.CharField(_("what"), max_length=12, choices=JobKind.choices, default=JobKind.BREAKDOWN)
    problem = models.CharField(_("what is wrong, or what is due"), max_length=250)
    stops_use = models.BooleanField(
        _("it cannot be used"), default=False, help_text=_("Marks it out of order until the job is done.")
    )
    reported_at = models.DateTimeField(_("reported"), default=timezone.now)
    reported_by = _user()
    done_at = models.DateTimeField(_("done"), null=True, blank=True)
    done_by_name = models.CharField(_("done by"), max_length=120, blank=True)
    work_done = models.CharField(_("what was done"), max_length=250, blank=True)
    cost = _amount(_("cost"), default=0)
    closed_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-reported_at", "-pk"]
        verbose_name = _("maintenance job")

    def __str__(self):
        return f"{self.asset}: {self.problem}"

    @property
    def days_down(self):
        end = self.done_at or timezone.now()
        return (timezone.localtime(end).date() - timezone.localtime(self.reported_at).date()).days
