"""Setting a new hospital up with the lists it cannot work without.

A hospital that signs up should be able to register a patient straight away. That
needs a branch, an MRN series and a few finance lists, so provisioning creates them
rather than presenting an empty system and a wall of forms.

Everything here is idempotent: re-running it on an established hospital tops up what
is missing and never overwrites what the hospital has edited.
"""

from decimal import Decimal

from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import tenant_context

from .models import (
    Branch,
    DiscountReason,
    DocumentSeries,
    PaymentKind,
    PaymentMode,
    ServiceCategory,
    ServiceKind,
    Tax,
    Unit,
)

#: Units of measure almost every hospital uses.
DEFAULT_UNITS = [
    ("Piece", "pc"),
    ("Tablet", "tab"),
    ("Capsule", "cap"),
    ("Bottle", "btl"),
    ("Vial", "vial"),
    ("Ampoule", "amp"),
    ("Millilitre", "ml"),
    ("Milligram", "mg"),
    ("Session", "sess"),
    ("Day", "day"),
]

DEFAULT_PAYMENT_MODES = [
    ("Cash", "CASH", PaymentKind.CASH, False),
    ("Card", "CARD", PaymentKind.CARD, True),
    ("bKash", "BKASH", PaymentKind.MOBILE, True),
    ("Nagad", "NAGAD", PaymentKind.MOBILE, True),
    ("Bank transfer", "BANK", PaymentKind.BANK, True),
    ("Cheque", "CHQ", PaymentKind.CHEQUE, True),
    ("On credit", "CREDIT", PaymentKind.CREDIT, False),
]

DEFAULT_DISCOUNT_REASONS = [
    ("Staff concession", "STAFF", Decimal("100.00"), False),
    ("Camp or screening", "CAMP", Decimal("50.00"), False),
    ("Financial hardship", "HARDSHIP", Decimal("100.00"), True),
    ("Management approval", "MGMT", Decimal("100.00"), True),
    ("Corporate agreement", "CORP", Decimal("30.00"), False),
]

DEFAULT_SERVICE_CATEGORIES = [
    ("Consultation", "CONS", ServiceKind.CONSULTATION),
    ("Procedure", "PROC", ServiceKind.PROCEDURE),
    ("Laboratory", "LAB", ServiceKind.INVESTIGATION),
    ("Radiology", "RAD", ServiceKind.INVESTIGATION),
    ("Accommodation", "ACCOM", ServiceKind.ACCOMMODATION),
    ("Nursing", "NURS", ServiceKind.PROCEDURE),
    ("Package", "PKG", ServiceKind.PACKAGE),
    ("Other", "OTH", ServiceKind.OTHER),
]


def branch_code_for(name, tenant):
    """A short unique branch code from the branch name, e.g. "Dhaka Main" -> DHAK."""
    letters = "".join(ch for ch in slugify(name).upper() if ch.isalnum()) or "BR"
    base = letters[:4]
    code, n = base, 1
    taken = set(Branch.objects.filter(tenant=tenant).values_list("code", flat=True))
    while code in taken:
        n += 1
        code = f"{base[:3]}{n}"
    return code


def ensure_main_branch(tenant, name=None):
    """The branch a brand-new hospital works in until it adds more."""
    with tenant_context(tenant):
        existing = Branch.objects.filter(is_main=True).first() or Branch.objects.first()
        if existing is not None:
            return existing
        label = name or tenant.name
        return Branch.objects.create(
            tenant=tenant,
            name=label,
            code=branch_code_for(label, tenant),
            is_main=True,
            phone=tenant.phone,
            email=tenant.email,
            address=tenant.address,
        )


def ensure_default_masters(tenant, branch=None):
    """Create the starter lists. Returns a count per list, for the command's output."""
    made = {}
    with tenant_context(tenant):
        branch = branch or ensure_main_branch(tenant)

        made["units"] = sum(
            Unit.objects.get_or_create(tenant=tenant, symbol=symbol, defaults={"name": name})[1]
            for name, symbol in DEFAULT_UNITS
        )
        made["payment_modes"] = sum(
            PaymentMode.objects.get_or_create(
                tenant=tenant,
                code=code,
                defaults={"name": name, "kind": kind, "needs_reference": needs_ref},
            )[1]
            for name, code, kind, needs_ref in DEFAULT_PAYMENT_MODES
        )
        made["discount_reasons"] = sum(
            DiscountReason.objects.get_or_create(
                tenant=tenant,
                code=code,
                defaults={"name": name, "max_percent": cap, "needs_approval": approval},
            )[1]
            for name, code, cap, approval in DEFAULT_DISCOUNT_REASONS
        )
        made["service_categories"] = sum(
            ServiceCategory.objects.get_or_create(
                tenant=tenant, code=code, defaults={"name": name, "kind": kind}
            )[1]
            for name, code, kind in DEFAULT_SERVICE_CATEGORIES
        )
        # A hospital that charges no VAT still wants the row, set to zero, so bills can
        # reference it without a special case.
        made["taxes"] = int(
            Tax.objects.get_or_create(
                tenant=tenant, name="VAT", defaults={"rate": Decimal("0.00"), "is_inclusive": False}
            )[1]
        )
        made["series"] = sum(
            DocumentSeries.objects.get_or_create(tenant=tenant, branch=None, key=key, defaults=defaults)[1]
            for key, defaults in DocumentSeries.DEFAULTS.items()
        )
    return made


def next_number(key, tenant, branch=None):
    """Thin wrapper so callers do not have to import the model to get a number."""
    return DocumentSeries.take(key, tenant=tenant, branch=branch)


#: What the setup screen shows as "still to do" for a hospital finding its feet.
SETUP_STEPS = [
    ("branch", _("Add your branches"), "masters:list", {"slug": "branches"}),
    ("department", _("Add departments"), "masters:list", {"slug": "departments"}),
    ("ward", _("Set up wards, rooms and beds"), "masters:list", {"slug": "wards"}),
    ("service", _("Build the service price list"), "masters:list", {"slug": "services"}),
]
