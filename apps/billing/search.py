"""Bills, receipts and claims in the search box."""

from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.core.search import register_search

from .models import Bill, Claim, Receipt


def _bills(term, request):
    rows = Bill.objects.filter(
        Q(number__icontains=term) | Q(patient__full_name__icontains=term) | Q(patient__mrn__icontains=term)
    ).select_related("patient")
    for bill in rows[:5]:
        yield {
            "title": f"{bill} -- {bill.patient.full_name}",
            "subtitle": f"{bill.total} / {bill.state['label']}",
            "url": bill.get_absolute_url(),
        }


def _receipts(term, request):
    rows = Receipt.objects.filter(
        Q(number__icontains=term) | Q(parts__reference__iexact=term)
    ).select_related("patient")
    for receipt in rows.distinct()[:5]:
        yield {
            "title": f"{receipt.number} -- {receipt.patient.full_name}",
            "subtitle": str(receipt.amount),
            "url": reverse("billing:receipt", args=[receipt.pk]),
        }


def _claims(term, request):
    rows = Claim.objects.filter(
        Q(number__icontains=term)
        | Q(claim_ref__icontains=term)
        | Q(preauth_ref__icontains=term)
        | Q(patient__full_name__icontains=term)
    ).select_related("patient", "payer")
    for claim in rows[:5]:
        yield {
            "title": f"{claim.number} -- {claim.patient.full_name}",
            "subtitle": f"{claim.payer} / {claim.get_status_display()}",
            "url": claim.get_absolute_url(),
        }


register_search("bills", label=_("Bills"), search=_bills, icon="card", permission="billing.view_bill")
register_search(
    "receipts", label=_("Receipts"), search=_receipts, icon="card", permission="billing.view_receipt"
)
register_search("claims", label=_("Claims"), search=_claims, icon="card", permission="billing.view_claim")
