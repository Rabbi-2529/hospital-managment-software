"""Everything that changes a donor, a bag or a request. Views only call this."""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.numbered import money
from apps.core.tenancy import tenant_context
from apps.masters.models import DocumentSeries
from apps.patients.models import BloodGroup

from .models import (
    DONOR_AGES,
    GROUPS,
    HOLD_HOURS,
    LEAST_HAEMOGLOBIN,
    LEAST_WEIGHT_KG,
    RETURN_MINUTES,
    BloodComponent,
    BloodIssue,
    BloodMinimum,
    BloodRequest,
    BloodUnit,
    ComponentKind,
    CrossMatch,
    Donation,
    DonationStatus,
    Donor,
    RequestStatus,
    Screening,
    UnitStatus,
    Urgency,
)

#: A bag of 450 ml leaves the machine heavier than the blood in it.
ANTICOAGULANT_ML = 100


class BloodBankError(ValidationError):
    """A refusal somebody at the bench can act on."""


def _text(value, limit=200):
    return (value or "").strip()[:limit]


# ------------------------------------------------------------------ who may have what


def _split(group):
    return group[:-1], group[-1] == "+"


def may_receive(kind, unit_group, patient_group):
    """Whether a unit of this group can go to a patient of that one.

    Cells carry the donor's antigens, so the patient must have every one of them. Plasma
    carries the donor's antibodies, so it runs the other way round, and Rh does not come
    into it. Whole blood carries both and has to be the same letters. Platelets are given
    across groups every day; the same group is only offered first.
    """
    if BloodGroup.UNKNOWN in (unit_group, patient_group) or not unit_group or not patient_group:
        return False
    if kind == ComponentKind.PLATELETS:
        return True
    unit, unit_rh = _split(unit_group)
    patient, patient_rh = _split(patient_group)
    unit_has, patient_has = set(unit) - {"O"}, set(patient) - {"O"}
    if kind == ComponentKind.PLASMA:
        return patient_has <= unit_has
    if unit_rh and not patient_rh:
        return False
    if kind == ComponentKind.WHOLE:
        return unit_has == patient_has
    return unit_has <= patient_has


def safe_without_knowing(kind, unit_group):
    """What may be given before anybody knows the patient's group."""
    if kind == ComponentKind.PLATELETS:
        return True
    if kind == ComponentKind.PLASMA:
        return _split(unit_group)[0] == "AB"
    return kind == ComponentKind.CELLS and unit_group == BloodGroup.O_NEG


def suits(request, unit):
    """Their record is not proof of a group. For red cells only a test on this sample is."""
    kind = unit.component.kind
    proven = request.group_tested_at or not unit.component.needs_match
    if request.blood_group == BloodGroup.UNKNOWN or not proven:
        return safe_without_knowing(kind, unit.blood_group)
    return may_receive(kind, unit.blood_group, request.blood_group)


def suitable_units(request, *, limit=30):
    """Units on the shelf this patient could have: same group first, then oldest first."""
    units = BloodUnit.objects.available().filter(component=request.component).select_related("component")
    failed = set(request.matches.filter(compatible=False).values_list("unit_id", flat=True))
    fits = [unit for unit in units if unit.pk not in failed and suits(request, unit)]
    fits.sort(key=lambda unit: (unit.blood_group != request.blood_group, unit.expires_on, unit.pk))
    return fits[:limit]


# ---------------------------------------------------------------------- donors


@transaction.atomic
def register_donor(donor, *, actor=None):
    """Number an unsaved donor. The same person twice is two histories and one too many."""
    with tenant_context(donor.tenant):
        twin = Donor.objects.filter(phone=donor.phone, date_of_birth=donor.date_of_birth).first()
        if twin is not None:
            raise BloodBankError(
                _("%(donor)s already has that phone number and date of birth.") % {"donor": twin}
            )
        donor.number = DocumentSeries.take("donor", tenant=donor.tenant)
        donor.registered_by = actor
        donor.save()
        return donor


@transaction.atomic
def defer(donor, *, reason, until=None, actor=None):
    """Not for now, or with no date, not ever."""
    if not _text(reason):
        raise BloodBankError(_("Say why."))
    if until and until <= timezone.localdate():
        raise BloodBankError(_("That day has already been."))
    with tenant_context(donor.tenant):
        donor.never_again, donor.deferred_until = until is None, until
        donor.deferral_reason = _text(reason)
        donor.save(update_fields=["never_again", "deferred_until", "deferral_reason", "updated_at"])
        return donor


@transaction.atomic
def allow_again(donor, *, reason):
    if not _text(reason):
        raise BloodBankError(_("Say why."))
    with tenant_context(donor.tenant):
        if Screening.objects.filter(donation__donor=donor).filter(
            Q(hiv="reactive") | Q(hbsag="reactive") | Q(hcv="reactive")
        ):
            raise BloodBankError(_("A donation of theirs was reactive. That cannot be lifted here."))
        donor.never_again, donor.deferred_until = False, None
        donor.deferral_reason = _text(reason)
        donor.save(update_fields=["never_again", "deferred_until", "deferral_reason", "updated_at"])
        return donor


def why_not_today(donor, *, weight, haemoglobin, on=None):
    """The first thing that stops them giving, or an empty string."""
    on = on or timezone.localdate()
    youngest, oldest = DONOR_AGES
    if donor.never_again:
        return _("They may not give blood: %(why)s") % {"why": donor.deferral_reason}
    if not youngest <= donor.age_on(on) <= oldest:
        return _("Donors are between %(a)s and %(b)s years old.") % {"a": youngest, "b": oldest}
    if donor.may_give_from > on:
        return _("They can give again from %(day)s.") % {"day": f"{donor.may_give_from:%d %b %Y}"}
    if weight < LEAST_WEIGHT_KG:
        return _("Under %(kg)s kg is too light to give.") % {"kg": LEAST_WEIGHT_KG}
    if haemoglobin < LEAST_HAEMOGLOBIN:
        return _("Haemoglobin under %(hb)s is too low to give.") % {"hb": LEAST_HAEMOGLOBIN}
    return ""


@transaction.atomic
def take_donation(donor, *, branch, weight, haemoglobin, actor=None, **details):
    with tenant_context(donor.tenant):
        donor = Donor.objects.select_for_update(of=("self",)).get(pk=donor.pk)
        taken_at = details.setdefault("taken_at", timezone.now())
        if taken_at > timezone.now():
            raise BloodBankError(_("That is in the future."))
        day = timezone.localtime(taken_at).date()
        stopped = why_not_today(donor, weight=weight, haemoglobin=haemoglobin, on=day)
        if stopped:
            raise BloodBankError(stopped)
        if details.get("kind") == "replacement" and not details.get("for_patient"):
            raise BloodBankError(_("Choose the patient it replaces blood for."))
        camp = details.get("camp")
        if camp and camp.on_date != day:
            raise BloodBankError(_("That camp was on %(day)s.") % {"day": f"{camp.on_date:%d %b %Y}"})
        donation = Donation(
            tenant=donor.tenant,
            donor=donor,
            branch=branch,
            weight=weight,
            haemoglobin=haemoglobin,
            taken_by=actor,
            number=DocumentSeries.take("donation", tenant=donor.tenant, branch=branch),
            **details,
        )
        donation.full_clean(exclude=["tenant"])
        donation.save()
        donor.last_gave_on = day
        donor.save(update_fields=["last_gave_on", "updated_at"])
        return donation


# --------------------------------------------------------- testing and separating


def _lock_donation(donation):
    return (
        Donation.objects.select_for_update(of=("self",)).select_related("donor", "branch").get(pk=donation.pk)
    )


@transaction.atomic
def separate(donation, *, parts, actor=None):
    """Make units of it: [(component, ml)]. Keeping it whole is one part."""
    with tenant_context(donation.tenant):
        donation = _lock_donation(donation)
        if donation.status in (DonationStatus.REACTIVE, DonationStatus.DISCARDED):
            raise BloodBankError(_("That bag was discarded."))
        if donation.units.exists():
            raise BloodBankError(_("That bag has been separated already."))
        parts = [(component, volume) for component, volume in parts if volume]
        if not parts:
            raise BloodBankError(_("Say how much of at least one component there was."))
        if len(parts) > 1 and any(component.kind == ComponentKind.WHOLE for component, _volume in parts):
            raise BloodBankError(_("It is either kept whole or separated, not both."))
        if sum(volume for _component, volume in parts) > donation.volume + ANTICOAGULANT_ML:
            raise BloodBankError(_("That is more than was taken from the donor."))
        clear = donation.status == DonationStatus.CLEAR
        day = timezone.localtime(donation.taken_at).date()
        made = []
        for component, volume in parts:
            unit = BloodUnit(
                tenant=donation.tenant,
                branch=donation.branch,
                donation=donation,
                number=f"{donation.number}-{component.code}",
                component=component,
                blood_group=donation.blood_group,
                volume=volume,
                collected_on=day,
                expires_on=day + timedelta(days=component.shelf_days),
                status=UnitStatus.AVAILABLE if clear else UnitStatus.QUARANTINE,
            )
            unit.full_clean(exclude=["tenant"])
            unit.save()
            made.append(unit)
        return made


@transaction.atomic
def screen(donation, *, blood_group, actor=None, note="", **results):
    """The laboratory's answer. One reactive test throws the whole bag away."""
    with tenant_context(donation.tenant):
        donation = _lock_donation(donation)
        if donation.status != DonationStatus.TAKEN:
            raise BloodBankError(_("That bag has its results already."))
        screening = Screening(
            tenant=donation.tenant,
            donation=donation,
            blood_group=blood_group,
            note=_text(note),
            tested_by=actor,
            **results,
        )
        screening.full_clean(exclude=["tenant"])
        screening.save()
        donation.blood_group = blood_group
        donor = donation.donor
        donor.blood_group = blood_group
        reactive = screening.reactive_to()
        if reactive:
            donation.status = DonationStatus.REACTIVE
            why = ", ".join(str(Screening.TESTS[name][0]) for name in reactive)
            _discard_units(donation.units.all(), _("Reactive: %(tests)s") % {"tests": why}, actor)
            # The donor has to be told and counselled, so the reason stays on their page
            # and not only on a bag that no longer exists.
            donor.deferral_reason = str(_("Reactive: %(tests)s") % {"tests": why})[:200]
            if any(Screening.TESTS[name][1] for name in reactive):
                donor.never_again, donor.deferred_until = True, None
            else:
                donor.deferred_until = timezone.localdate() + timedelta(days=Screening.WAIT_DAYS)
        else:
            donation.status = DonationStatus.CLEAR
            donation.units.filter(status=UnitStatus.QUARANTINE).update(
                status=UnitStatus.AVAILABLE, blood_group=blood_group, updated_at=timezone.now()
            )
        donation.save()
        donor.save()
        return screening


def _discard_units(units, reason, actor):
    for unit in units:
        unit.status = UnitStatus.DISCARDED
        unit.discarded_at, unit.discarded_by = timezone.now(), actor
        unit.discard_reason = str(reason)[:200]
        unit.save()


@transaction.atomic
def discard_donation(donation, *, reason, actor=None):
    """A clot, a leak, a short bag: before anything was made of it."""
    if not _text(reason):
        raise BloodBankError(_("Say why."))
    with tenant_context(donation.tenant):
        donation = _lock_donation(donation)
        if donation.status in (DonationStatus.REACTIVE, DonationStatus.DISCARDED) or donation.units.exists():
            raise BloodBankError(_("Discard the units made from it instead."))
        donation.status, donation.discard_reason = DonationStatus.DISCARDED, _text(reason)
        donation.save(update_fields=["status", "discard_reason", "updated_at"])
        return donation


# ----------------------------------------------------------------------- stock


@transaction.atomic
def receive_unit(unit, *, branch, actor=None):
    """A bag from another bank. Their tests stand behind it, so it goes on the shelf."""
    if not _text(unit.came_from) or not unit.blood_group:
        raise BloodBankError(_("Enter where it came from and its group."))
    with tenant_context(unit.tenant):
        today = timezone.localdate()
        if unit.collected_on > today:
            raise BloodBankError(_("It cannot have been collected after today."))
        if unit.expires_on < today:
            raise BloodBankError(_("It is already past its date."))
        unit.branch, unit.status = branch, UnitStatus.AVAILABLE
        unit.number = DocumentSeries.take("donation", tenant=unit.tenant, branch=branch)
        unit.full_clean(exclude=["tenant"])
        unit.save()
        return unit


def _lock_unit(unit):
    return BloodUnit.objects.select_for_update(of=("self",)).select_related("component").get(pk=unit.pk)


@transaction.atomic
def discard_unit(unit, *, reason, actor=None):
    if not _text(reason):
        raise BloodBankError(_("Say why."))
    with tenant_context(unit.tenant):
        unit = _lock_unit(unit)
        if not unit.is_here:
            raise BloodBankError(_("That unit is not in the fridge."))
        unit.matches.holding().update(released_at=timezone.now())
        _discard_units([unit], _text(reason), actor)
        return unit


def discard_expired(tenant, *, actor=None):
    """Everything past its date that is still in the fridge. Returns how many."""
    with tenant_context(tenant):
        units = list(BloodUnit.objects.expired())
        for unit in units:
            discard_unit(unit, reason=str(_("Expired")), actor=actor)
        return len(units)


def release_stale(tenant):
    """Let go of units held longer than the sample they were matched on is good for."""
    with tenant_context(tenant):
        old = CrossMatch.objects.holding().filter(tested_at__lt=timezone.now() - timedelta(hours=HOLD_HOURS))
        count = 0
        for match in old.select_related("unit"):
            release(match)
            count += 1
        return count


@transaction.atomic
def set_minimums(tenant, wanted):
    """{(component id, group): units}. Nought takes the line away."""
    with tenant_context(tenant):
        for (component, group), units in wanted.items():
            if units:
                BloodMinimum.objects.update_or_create(
                    tenant=tenant, component_id=component, blood_group=group, defaults={"units": units}
                )
            else:
                BloodMinimum.objects.filter(component_id=component, blood_group=group).delete()


def stock_table(branch=None):
    """A row for each component and a cell for each group, with what is missing marked."""
    units = BloodUnit.objects.available()
    if branch is not None:
        units = units.filter(branch=branch)
    counts = {
        (row["component_id"], row["blood_group"]): row["n"]
        for row in units.order_by().values("component_id", "blood_group").annotate(n=Count("pk"))
    }
    least = {(row.component_id, row.blood_group): row.units for row in BloodMinimum.objects.all()}
    rows = []
    for component in BloodComponent.objects.active():
        cells = []
        for group, _label in GROUPS:
            key = (component.pk, group)
            have, need = counts.get(key, 0), least.get(key, 0)
            cells.append({"group": group, "have": have, "least": need, "short": max(need - have, 0)})
        rows.append({"component": component, "cells": cells, "total": sum(cell["have"] for cell in cells)})
    return rows


def shortages(branch=None):
    return [
        {"component": row["component"], **cell}
        for row in stock_table(branch)
        for cell in row["cells"]
        if cell["short"]
    ]


# -------------------------------------------------------- asking, matching, giving


@transaction.atomic
def ask(*, patient, branch, component, units, reason, actor=None, admission=None, **details):
    with tenant_context(patient.tenant):
        if patient.is_deceased:
            raise BloodBankError(_("This patient is recorded as deceased."))
        if admission is None:
            admission = patient.admissions.in_house().first()
        elif admission.patient_id != patient.pk:
            raise BloodBankError(_("That stay belongs to somebody else."))
        needed_by = details.get("needed_by")
        if needed_by and needed_by < timezone.now() - timedelta(minutes=5):
            raise BloodBankError(_("It cannot be needed by a time that has passed."))
        row = BloodRequest(
            tenant=patient.tenant,
            patient=patient,
            admission=admission,
            branch=branch,
            component=component,
            units=units,
            reason=_text(reason),
            blood_group=patient.blood_group,
            asked_by=actor,
            number=DocumentSeries.take("blood_request", tenant=patient.tenant, branch=branch),
            **details,
        )
        row.full_clean(exclude=["tenant"])
        row.save()
        return row


def _lock_request(request):
    row = (
        BloodRequest.objects.select_for_update(of=("self",))
        .select_related("component", "patient")
        .get(pk=request.pk)
    )
    if row.status != RequestStatus.WAITING:
        raise BloodBankError(_("That request is closed."))
    return row


@transaction.atomic
def record_group(request, *, blood_group, actor=None):
    """The group found on this patient's own sample.

    When it is not what their record says, one of the two samples came from somebody
    else. Nothing is given until a person has found out which.
    """
    release_stale(request.tenant)
    with tenant_context(request.tenant):
        request = _lock_request(request)
        patient = request.patient
        known = patient.blood_group != BloodGroup.UNKNOWN
        if known and patient.blood_group != blood_group:
            raise BloodBankError(
                _("Their record says %(known)s. Take a new sample, and correct the record if it was wrong.")
                % {"known": patient.blood_group}
            )
        if not known:
            patient.blood_group = blood_group
            patient.save(update_fields=["blood_group", "updated_at"])
        request.blood_group, request.group_tested_at = blood_group, timezone.now()
        request.save(update_fields=["blood_group", "group_tested_at", "updated_at"])
        return request


def _still_wanted(request):
    return request.units - request.given


def _take_from_shelf(unit):
    unit = _lock_unit(unit)
    if unit.status != UnitStatus.AVAILABLE:
        raise BloodBankError(_("%(unit)s is no longer on the shelf.") % {"unit": unit})
    if unit.is_expired:
        raise BloodBankError(_("%(unit)s is past its date.") % {"unit": unit})
    return unit


@transaction.atomic
def cross_match(request, *, unit, compatible, note="", actor=None):
    """Test one unit against this patient's sample. A good one is held for them."""
    with tenant_context(request.tenant):
        request = _lock_request(request)
        if not request.group_tested_at:
            raise BloodBankError(_("Test the patient's group on this sample first."))
        unit = _take_from_shelf(unit)
        if unit.component_id != request.component_id:
            raise BloodBankError(_("They asked for %(what)s.") % {"what": request.component})
        if not may_receive(unit.component.kind, unit.blood_group, request.blood_group):
            raise BloodBankError(
                _("%(unit)s blood cannot be given to a patient who is %(patient)s.")
                % {"unit": unit.blood_group, "patient": request.blood_group}
            )
        if request.matches.filter(unit=unit, compatible=False).exists():
            raise BloodBankError(_("That unit has already failed against this patient."))
        if compatible and request.matches.holding().count() >= _still_wanted(request):
            raise BloodBankError(_("Enough units are held for this request already."))
        match = CrossMatch.objects.create(
            tenant=request.tenant,
            request=request,
            unit=unit,
            compatible=compatible,
            note=_text(note),
            tested_by=actor,
        )
        if compatible:
            unit.status = UnitStatus.HELD
            unit.save(update_fields=["status", "updated_at"])
        return match


@transaction.atomic
def release(match):
    """Put a held unit back for anybody."""
    with tenant_context(match.tenant):
        unit = _lock_unit(match.unit)
        if not CrossMatch.objects.holding().filter(pk=match.pk).exists():
            raise BloodBankError(_("That unit is not being held."))
        match.released_at = timezone.now()
        match.save(update_fields=["released_at", "updated_at"])
        if unit.status == UnitStatus.HELD:
            unit.status = UnitStatus.AVAILABLE
            unit.save(update_fields=["status", "updated_at"])
        return match


@transaction.atomic
def issue(request, *, taken_by, match=None, unit=None, unmatched_reason="", actor=None):
    """Hand a unit over: one held by a cross-match, or one straight off the shelf.

    Plasma and platelets come off the shelf by group. Red cells only do in an emergency,
    with the reason written down.
    """
    if not _text(taken_by):
        raise BloodBankError(_("Write who is taking it."))
    with tenant_context(request.tenant):
        request = _lock_request(request)
        if _still_wanted(request) < 1:
            raise BloodBankError(_("Every bag they asked for has been given."))
        reason = _text(unmatched_reason)
        if match is not None:
            match = request.matches.holding().select_related("unit").filter(pk=match.pk).first()
            if match is None:
                raise BloodBankError(_("That unit is not being held for this patient."))
            if match.is_stale:
                raise BloodBankError(
                    _("It was matched more than %(h)s hours ago. Match it again.") % {"h": HOLD_HOURS}
                )
            unit, reason = _lock_unit(match.unit), ""
            if unit.is_expired:
                raise BloodBankError(_("%(unit)s is past its date.") % {"unit": unit})
        else:
            unit = _issue_unmatched(request, unit, reason)
            if not unit.component.needs_match:
                reason = ""
        row = BloodIssue.objects.create(
            tenant=request.tenant,
            number=DocumentSeries.take("blood_issue", tenant=request.tenant, branch=request.branch),
            request=request,
            unit=unit,
            match=match,
            unmatched_reason=reason,
            charge=money(unit.component.charge),
            issued_by=actor,
            taken_by=_text(taken_by, 120),
        )
        unit.status = UnitStatus.ISSUED
        unit.save(update_fields=["status", "updated_at"])
        if _still_wanted(request) < 1:
            request.status, request.closed_at = RequestStatus.DONE, timezone.now()
            request.save(update_fields=["status", "closed_at", "updated_at"])
            for spare in request.matches.holding():
                release(spare)
        return row


def _issue_unmatched(request, unit, reason):
    if unit is None:
        raise BloodBankError(_("Choose a unit."))
    unit = _take_from_shelf(unit)
    if unit.component_id != request.component_id:
        raise BloodBankError(_("They asked for %(what)s.") % {"what": request.component})
    if unit.component.needs_match:
        if request.urgency != Urgency.EMERGENCY:
            raise BloodBankError(_("Only an emergency goes without a cross-match."))
        if not reason:
            raise BloodBankError(
                _("Write why it could not wait for the cross-match, and which doctor said so.")
            )
    if not suits(request, unit):
        raise BloodBankError(_("%(unit)s cannot be given to this patient.") % {"unit": unit})
    return unit


@transaction.atomic
def cancel_request(request, *, reason, actor=None):
    if not _text(reason):
        raise BloodBankError(_("Say why."))
    with tenant_context(request.tenant):
        request = _lock_request(request)
        for match in request.matches.holding():
            release(match)
        request.status, request.closed_at = RequestStatus.CANCELLED, timezone.now()
        request.cancel_reason = _text(reason)
        request.save(update_fields=["status", "closed_at", "cancel_reason", "updated_at"])
        return request


@transaction.atomic
def bring_back(issue, *, reason, kept_cold=False, actor=None):
    """Not used after all. It goes back on the shelf only if it never warmed up."""
    if not _text(reason):
        raise BloodBankError(_("Say why."))
    with tenant_context(issue.tenant):
        issue = BloodIssue.objects.select_for_update(of=("self",)).select_related("request").get(pk=issue.pk)
        if issue.returned_at:
            raise BloodBankError(_("It was brought back already."))
        if issue.reaction_at:
            raise BloodBankError(_("It was given to the patient: a reaction was reported."))
        now = timezone.now()
        out_for = now - issue.issued_at
        if kept_cold and out_for > timedelta(minutes=RETURN_MINUTES):
            raise BloodBankError(
                _("It has been out for more than %(m)s minutes, so it cannot go back on the shelf.")
                % {"m": RETURN_MINUTES}
            )
        issue.returned_at, issue.returned_by, issue.return_reason = now, actor, _text(reason)
        issue.save()
        unit = _lock_unit(issue.unit)
        if kept_cold and not unit.is_expired:
            unit.status = UnitStatus.AVAILABLE
            unit.save(update_fields=["status", "updated_at"])
        else:
            _discard_units([unit], _("Brought back: %(why)s") % {"why": _text(reason)}, actor)
        request = issue.request
        if request.status == RequestStatus.DONE:
            request.status, request.closed_at = RequestStatus.WAITING, None
            request.save(update_fields=["status", "closed_at", "updated_at"])
        return issue


@transaction.atomic
def report_reaction(issue, *, reaction, actor=None):
    if not _text(reaction):
        raise BloodBankError(_("Write what happened."))
    with tenant_context(issue.tenant):
        issue = BloodIssue.objects.select_for_update(of=("self",)).get(pk=issue.pk)
        if issue.returned_at:
            raise BloodBankError(_("That unit was brought back unused."))
        issue.reaction, issue.reaction_at = _text(reaction, 250), timezone.now()
        issue.reaction_by = actor
        issue.save(update_fields=["reaction", "reaction_at", "reaction_by", "updated_at"])
        return issue


def ensure_default_components(tenant):
    """The components every bank makes, so the first bag can be separated on day one."""
    made = 0
    with tenant_context(tenant):
        for name, code, kind, days, storage in (
            (_("Whole blood"), "WB", ComponentKind.WHOLE, 35, "2 to 6 °C"),
            (_("Packed red cells"), "PRBC", ComponentKind.CELLS, 42, "2 to 6 °C"),
            (_("Fresh frozen plasma"), "FFP", ComponentKind.PLASMA, 365, "-30 °C"),
            (_("Platelet concentrate"), "PLT", ComponentKind.PLATELETS, 5, "20 to 24 °C, shaken"),
            (_("Cryoprecipitate"), "CRYO", ComponentKind.PLASMA, 365, "-30 °C"),
        ):
            made += BloodComponent.objects.get_or_create(
                tenant=tenant,
                code=code,
                defaults={"name": str(name), "kind": kind, "shelf_days": days, "storage": storage},
            )[1]
    return made
