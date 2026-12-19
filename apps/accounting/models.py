"""The books: a chart of accounts, and journal entries that always balance.

Rebuilt from MediPOS's. A money account is not a list of its own here: each way of paying the
hospital already keeps (cash, card, bKash, the bank) is one, so a receipt taken by bKash lands
in the bKash account without anybody choosing it twice.
"""

from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TenantOwnedModel
from apps.core.numbered import NumberedModel, unique_number

CENT = Decimal("0.01")
MONEY = {"max_digits": 14, "decimal_places": 2, "default": Decimal(0)}


def _user():
    return models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )


class AccountType(models.TextChoices):
    ASSET = "asset", _("Asset")
    LIABILITY = "liability", _("Liability")
    EQUITY = "equity", _("Owner's equity")
    INCOME = "income", _("Income")
    EXPENSE = "expense", _("Expense")


class Account(TenantOwnedModel):
    """A line in the chart of accounts. Every journal line debits or credits one of these."""

    code = models.CharField(_("code"), max_length=10)
    name = models.CharField(_("name"), max_length=100)
    type = models.CharField(_("type"), max_length=10, choices=AccountType.choices)
    #: An account the books post to by themselves ("sales", "payable"...). Shown in the
    #: reader's language, and never renamed or closed.
    system_key = models.CharField(max_length=30, blank=True, editable=False)
    #: The way of paying this money account is, when it is one.
    mode = models.OneToOneField(
        "masters.PaymentMode",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="ledger_account",
        editable=False,
    )
    description = models.CharField(_("description"), max_length=200, blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    class Meta:
        ordering = ["code"]
        verbose_name = _("account")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_books_account_code"),
            models.UniqueConstraint(
                fields=["tenant", "system_key"],
                condition=Q(system_key__gt=""),
                name="uniq_books_system_account",
            ),
        ]
        permissions = [("report_account", "Can see the accounts' reports")]

    def __str__(self):
        return f"{self.code} {self.label}"

    def get_absolute_url(self):
        return reverse("accounting:account", args=[self.pk])

    @property
    def label(self):
        from .chart import system_label

        if self.mode_id:
            return self.mode.name
        return system_label(self.system_key) or self.name

    @property
    def debit_normal(self):
        """Assets and expenses grow with debits; the rest with credits."""
        return self.type in (AccountType.ASSET, AccountType.EXPENSE)

    @property
    def is_locked(self):
        return bool(self.system_key or self.mode_id)


class JournalEntry(NumberedModel):
    """One balanced transaction. A document posts its own; somebody may add one by hand."""

    branch = models.ForeignKey(
        "masters.Branch", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    date = models.DateField(_("date"), default=timezone.localdate)
    memo = models.CharField(_("what it is"), max_length=250, blank=True)
    #: What posted it ("bill", "pharmacy_sale"...), and which one. Empty: made by hand.
    source_type = models.CharField(max_length=30, blank=True)
    source_id = models.PositiveBigIntegerField(null=True, blank=True)
    source_label = models.CharField(max_length=40, blank=True)
    made_by = _user()

    class Meta:
        ordering = ["-date", "-pk"]
        verbose_name = _("journal entry")
        verbose_name_plural = _("journal entries")
        constraints = [
            unique_number("journalentry"),
            models.UniqueConstraint(
                fields=["tenant", "source_type", "source_id"],
                condition=Q(source_id__isnull=False),
                name="uniq_books_entry_per_document",
            ),
        ]
        indexes = [models.Index(fields=["tenant", "date"], name="books_entry_date")]

    def get_absolute_url(self):
        return reverse("accounting:entry", args=[self.pk])

    @property
    def is_manual(self):
        return not self.source_type

    @property
    def total(self):
        return sum((line.debit for line in self.lines.all()), Decimal(0))


class JournalLine(TenantOwnedModel):
    entry = models.ForeignKey(JournalEntry, on_delete=models.CASCADE, related_name="lines")
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="lines")
    debit = models.DecimalField(_("debit"), **MONEY)
    credit = models.DecimalField(_("credit"), **MONEY)
    memo = models.CharField(_("note"), max_length=200, blank=True)

    class Meta:
        ordering = ["pk"]
        verbose_name = _("journal line")
        indexes = [models.Index(fields=["tenant", "account"], name="books_line_account")]


class EntryKind(models.TextChoices):
    EXPENSE = "expense", _("Expense")
    INCOME = "income", _("Income")


class MoneyEntry(NumberedModel):
    """Money out or in that is not a bill or a sale: the rent, the electricity, a commission."""

    kind = models.CharField(_("kind"), max_length=10, choices=EntryKind.choices)
    branch = models.ForeignKey(
        "masters.Branch", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    date = models.DateField(_("date"), default=timezone.localdate)
    account = models.ForeignKey(
        Account, on_delete=models.PROTECT, related_name="money_entries", verbose_name=_("what for")
    )
    mode = models.ForeignKey(
        "masters.PaymentMode", on_delete=models.PROTECT, related_name="+", verbose_name=_("paid from or into")
    )
    amount = models.DecimalField(
        _("amount"), max_digits=14, decimal_places=2, validators=[MinValueValidator(CENT)]
    )
    reference = models.CharField(
        _("reference"), max_length=100, blank=True, help_text=_("Bill, cheque or transaction number.")
    )
    note = models.CharField(_("note"), max_length=200, blank=True)
    made_by = _user()

    class Meta:
        ordering = ["-date", "-pk"]
        verbose_name = _("expense or income")
        verbose_name_plural = _("expenses and income")
        constraints = [unique_number("moneyentry")]


class MoveKind(models.TextChoices):
    TRANSFER = "transfer", _("From one account to another")
    DEPOSIT = "deposit", _("The owner puts money in")
    WITHDRAW = "withdraw", _("The owner takes money out")


class FundMove(NumberedModel):
    """Money moved between the hospital's own accounts, or put in or taken out by its owner."""

    kind = models.CharField(_("kind"), max_length=10, choices=MoveKind.choices, default=MoveKind.TRANSFER)
    branch = models.ForeignKey(
        "masters.Branch", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    date = models.DateField(_("date"), default=timezone.localdate)
    from_mode = models.ForeignKey(
        "masters.PaymentMode",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("from"),
    )
    to_mode = models.ForeignKey(
        "masters.PaymentMode",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("to"),
    )
    amount = models.DecimalField(
        _("amount"), max_digits=14, decimal_places=2, validators=[MinValueValidator(CENT)]
    )
    note = models.CharField(_("note"), max_length=200, blank=True)
    made_by = _user()

    class Meta:
        ordering = ["-date", "-pk"]
        verbose_name = _("money moved")
        verbose_name_plural = _("money moved")
        constraints = [unique_number("fundmove")]
