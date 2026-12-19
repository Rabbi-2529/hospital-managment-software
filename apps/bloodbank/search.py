"""Donors, bags and requests in the search box."""

from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from apps.core.search import register_search

from .models import BloodRequest, BloodUnit, Donor


def _donors(term, request):
    for donor in Donor.objects.search(term)[:5]:
        yield {
            "title": donor.full_name,
            "subtitle": f"{donor.number} / {donor.get_blood_group_display()}",
            "url": donor.get_absolute_url(),
        }


def _units(term, request):
    rows = BloodUnit.objects.filter(Q(number__icontains=term) | Q(their_number__icontains=term))
    for unit in rows.select_related("component")[:5]:
        yield {"title": str(unit), "subtitle": str(unit.state()), "url": unit.get_absolute_url()}


def _requests(term, request):
    rows = BloodRequest.objects.filter(
        Q(number__icontains=term) | Q(patient__full_name__icontains=term) | Q(patient__mrn__icontains=term)
    )
    for row in rows.select_related("patient", "component")[:5]:
        yield {
            "title": f"{row.number} -- {row.patient.full_name}",
            "subtitle": f"{row.units} x {row.component} / {row.get_status_display()}",
            "url": row.get_absolute_url(),
        }


register_search("donors", label=_("Donors"), search=_donors, icon="heart", permission="bloodbank.view_donor")
register_search(
    "blood_units", label=_("Blood"), search=_units, icon="heart", permission="bloodbank.view_bloodunit"
)
register_search(
    "blood_requests",
    label=_("Blood requests"),
    search=_requests,
    icon="heart",
    permission="bloodbank.view_bloodrequest",
)
