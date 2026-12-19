"""Registering, finding duplicates of, and merging patients."""

from dataclasses import dataclass
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.crypto import digest
from apps.core.events import announce
from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries

from .models import Patient, PatientMerge

#: How confident a duplicate match is. Shown to the person registering, never acted on
#: automatically -- two brothers with one phone between them are not one patient.
CERTAIN = "certain"
LIKELY = "likely"
POSSIBLE = "possible"

CONFIDENCE_ORDER = {CERTAIN: 0, LIKELY: 1, POSSIBLE: 2}


@dataclass
class DuplicateMatch:
    patient: Patient
    confidence: str
    reason: str

    @property
    def badge_class(self):
        return {
            CERTAIN: "badge-danger",
            LIKELY: "badge-warning",
            POSSIBLE: "badge-info",
        }[self.confidence]


def assign_mrn(patient, branch=None):
    """Give a patient their registration number, if they have none yet."""
    if patient.mrn:
        return patient.mrn
    patient.mrn = DocumentSeries.take("mrn", tenant=patient.tenant, branch=branch or patient.branch)
    return patient.mrn


@transaction.atomic
def register_patient(*, tenant, branch, actor=None, **fields):
    """Create a patient with a number. The one way a patient comes into being."""
    with tenant_context(tenant):
        patient = Patient(tenant=tenant, branch=branch, registered_by=actor, **fields)
        assign_mrn(patient, branch=branch)
        patient.full_clean(exclude=["tenant", "mrn"])
        patient.save()
        announce("patient_registered", patient)
    return patient


def find_duplicates(*, tenant, full_name="", phone="", nid="", date_of_birth=None, exclude_pk=None):
    """Records that might already be this person.

    Ordered strongest first. Deliberately generous: a receptionist glancing at three
    suggestions costs seconds, while a patient with two records costs a hospital a
    duplicated workup and, once in a while, a missed allergy.
    """
    with tenant_context(tenant):
        found: dict[int, DuplicateMatch] = {}

        def add(queryset, confidence, reason):
            for patient in queryset[:10]:
                existing = found.get(patient.pk)
                if existing is None or CONFIDENCE_ORDER[confidence] < CONFIDENCE_ORDER[existing.confidence]:
                    found[patient.pk] = DuplicateMatch(patient, confidence, reason)

        base = Patient.objects.active()
        if exclude_pk:
            base = base.exclude(pk=exclude_pk)

        nid = (nid or "").strip()
        if nid:
            add(base.filter(nid_digest=digest(nid)), CERTAIN, _("same national ID"))

        phone = (phone or "").strip()
        if len(phone) >= 6:
            add(
                base.filter(Q(phone=phone) | Q(alt_phone=phone)),
                LIKELY,
                _("same phone number"),
            )

        name = (full_name or "").strip()
        if len(name) >= 3:
            if date_of_birth:
                add(
                    base.filter(full_name__iexact=name, date_of_birth=date_of_birth),
                    CERTAIN,
                    _("same name and date of birth"),
                )
                # Within a year either way catches the estimated dates of birth that
                # come from "about forty", which would otherwise never match.
                window = (date_of_birth - timedelta(days=365), date_of_birth + timedelta(days=365))
                add(
                    base.filter(full_name__iexact=name, date_of_birth__range=window),
                    LIKELY,
                    _("same name, similar age"),
                )
            add(base.filter(full_name__iexact=name), POSSIBLE, _("same name"))

        return sorted(found.values(), key=lambda m: (CONFIDENCE_ORDER[m.confidence], m.patient.full_name))


#: Related sets moved from the loser to the winner of a merge. Each is a reverse
#: accessor on Patient. `tests/test_patients.py` fails when a new model points at a
#: patient and is in neither this list nor the one below, because for five phases it
#: was nobody's job to remember, and merging two records hid half of the history.
MERGE_RELATIONS = [
    "kin",
    "allergies",
    "conditions",
    "policies",
    "documents",
    "appointments",
    "waiting_list",
    "consultations",
    "vitals",
    "prescriptions",
    "certificates",
    "lab_orders",
    "imaging_studies",
    "admissions",
    "bed_reservations",
    "death_record",
    "pharmacy_sales",
    "pharmacy_customers",
    "surgeries",
    "emergency_visits",
    "bills",
    "waived_charges",
    "receipts",
    "refunds",
    "claims",
    "blood_donations",
    "blood_requests",
    "ambulance_trips",
    "messages",
    "contact_choice",
    "portal_links",
    "portal_invites",
    "online_payments",
]

#: Relations that record the merging itself, and so stay where they are.
MERGE_STAYS = ["merged_from", "merges_won", "merges_lost"]


def _why_not_merge(keep, merge):
    """Two records that cannot both be one person, or not yet."""
    if keep.admissions.in_house().exists() and merge.admissions.in_house().exists():
        return "Both records are in a bed at this moment. Discharge one of them first."
    if getattr(keep, "death_record", None) and getattr(merge, "death_record", None):
        return "Both records have a death certificate, so they are probably two people."
    return ""


@transaction.atomic
def merge_patients(*, keep, merge, actor=None, reason=""):
    """Fold `merge` into `keep`.

    Nothing is deleted. The losing record is flagged, pointed at the winner and left
    readable, so an old MRN on a paper file still leads somewhere.
    """
    if keep.pk == merge.pk:
        raise ValueError("A patient cannot be merged into itself.")
    if keep.tenant_id != merge.tenant_id:
        raise ValueError("Those patients belong to different hospitals.")
    if merge.is_merged:
        raise ValueError("That record has already been merged away.")

    moved, left = {}, {}
    with tenant_context(keep.tenant):
        if refusal := _why_not_merge(keep, merge):
            raise ValueError(refusal)
        for relation in MERGE_RELATIONS:
            shifted, kept_back = _move_rows(_rows_of(merge, relation), keep)
            if shifted:
                moved[relation] = shifted
            if kept_back:
                left[relation] = kept_back

        # Fill blanks on the surviving record rather than overwrite it: the person
        # doing the merge chose which record to keep, and that choice should hold.
        for field in [
            "phone",
            "alt_phone",
            "email",
            "address",
            "city",
            "district",
            "postcode",
            "nid",
            "passport_no",
            "birth_certificate_no",
            "guardian_name",
            "occupation",
            "religion",
            "photo",
        ]:
            if not getattr(keep, field) and getattr(merge, field):
                setattr(keep, field, getattr(merge, field))
        if keep.date_of_birth is None and merge.date_of_birth:
            keep.date_of_birth = merge.date_of_birth
            keep.dob_is_estimated = merge.dob_is_estimated
        if merge.is_deceased and not keep.is_deceased:
            keep.is_deceased = True
            keep.died_on = merge.died_on
        if merge.notes:
            stamp = timezone.localdate().isoformat()
            keep.notes = f"{keep.notes}\n\n[{stamp}] Merged from {merge.mrn}: {merge.notes}".strip()
        keep.save()

        merge.is_merged = True
        merge.merged_into = keep
        merge.is_deleted = True
        merge.deleted_at = timezone.now()
        merge.save(update_fields=["is_merged", "merged_into", "is_deleted", "deleted_at", "updated_at"])

        record = PatientMerge.objects.create(
            tenant=keep.tenant,
            kept=keep,
            merged=merge,
            merged_mrn=merge.mrn,
            reason=reason,
            moved=moved,
            left_behind=left,
            performed_by=actor,
        )
    return record


def _rows_of(patient, relation):
    """The rows behind a reverse accessor, whether it leads to many or to one."""
    related = getattr(patient, relation, None)
    if related is None:
        return []
    return list(related.all()) if hasattr(related, "all") else [related]


def _move_rows(rows, keep):
    """Reattach a related set to `keep`, row by row, skipping ones it already has.

    Two records of the same person usually carry the same facts -- the same penicillin
    allergy, the same wife as next of kin -- and those sets are unique per patient. A
    bulk `update(patient=keep)` therefore walks straight into the uniqueness
    constraint and takes the whole merge down with it, which is how merging the first
    real pair of duplicates produced a 500.

    A row that would collide is left attached to the record being merged away. That
    record survives as a pointer, so nothing is lost, and the surviving patient keeps
    the copy that was already theirs.
    """
    moved = skipped = 0
    for row in rows:
        try:
            with transaction.atomic():
                row.patient = keep
                row.save(update_fields=["patient"])
            moved += 1
        except IntegrityError:
            skipped += 1
    return moved, skipped


def resolve_mrn(tenant, mrn):
    """Find a patient by MRN, following a merge to the record that survived."""
    with tenant_context(tenant):
        patient = Patient.objects.filter(mrn__iexact=(mrn or "").strip()).first()
        while patient is not None and patient.is_merged and patient.merged_into_id:
            patient = patient.merged_into
        return patient
