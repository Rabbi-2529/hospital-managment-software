"""Blood, from somebody's arm to somebody else's.

A `Donation` is one bag taken from one `Donor`. It is tested (`Screening`) and split into
`BloodUnit`s, and either can be done first: platelets do not wait for a laboratory. Until
the tests come back clear every unit sits in quarantine, where nothing can reach it.

A ward asks with a `BloodRequest`. A `CrossMatch` holds one unit for one patient, and a
`BloodIssue` hands it over. `bank.py` decides who may have what; nothing else changes
where a unit is.
"""

from datetime import timedelta

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.choices import Gender
from apps.core.crypto import EncryptedCharField
from apps.core.models import TenantManager, TenantOwnedModel, TenantQuerySet
from apps.core.numbered import ActiveQuerySet, NumberedModel, amount_field, unique_number, user_key
from apps.patients.models import BloodGroup

#: A real group. "Not known" is an answer about a patient, not a label for a bag.
GROUPS = [(value, label) for value, label in BloodGroup.choices if value != BloodGroup.UNKNOWN]

#: How long a donor waits before giving again, in days.
GAP_DAYS = {Gender.MALE: 90, Gender.FEMALE: 120}
GAP_OTHERWISE = 120
DONOR_AGES = (18, 60)
LEAST_WEIGHT_KG = 45
LEAST_HAEMOGLOBIN = 12
#: A cross-matched unit is kept for its patient this long. The sample is too old after.
HOLD_HOURS = 72
#: Out of the fridge for longer than this, a unit does not go back on the shelf.
RETURN_MINUTES = 30
EXPIRING_DAYS = 7


class ComponentKind(models.TextChoices):
    """What decides who may have it: cells need a match one way, plasma the other."""

    WHOLE = "whole", _("Whole blood")
    CELLS = "cells", _("Red cells")
    PLASMA = "plasma", _("Plasma or cryoprecipitate")
    PLATELETS = "platelets", _("Platelets")


class BloodComponent(TenantOwnedModel):
    name = models.CharField(_("name"), max_length=80)
    code = models.CharField(_("code"), max_length=15)
    kind = models.CharField(_("what it is"), max_length=10, choices=ComponentKind.choices)
    shelf_days = models.PositiveSmallIntegerField(
        _("keeps for (days)"), validators=[MinValueValidator(1), MaxValueValidator(1830)]
    )
    storage = models.CharField(_("kept at"), max_length=60, blank=True)
    charge = amount_field(_("charge for one bag"), help_text=_("Processing, testing and cross-match."))
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("blood component")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_bloodcomponent_code_per_tenant"),
        ]

    def __str__(self):
        return self.name

    @property
    def needs_match(self):
        """Red cells are tested against the patient's own blood. Plasma goes by group."""
        return self.kind in (ComponentKind.WHOLE, ComponentKind.CELLS)


class BloodMinimum(TenantOwnedModel):
    """How many bags of one group should always be there. Below it is a shortage."""

    component = models.ForeignKey(BloodComponent, on_delete=models.CASCADE, related_name="minimums")
    blood_group = models.CharField(_("group"), max_length=8, choices=GROUPS)
    units = models.PositiveSmallIntegerField(_("at least"), default=0)

    class Meta:
        ordering = ["component__name", "blood_group"]
        verbose_name = _("least to keep")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "component", "blood_group"], name="uniq_bloodminimum_per_group"
            ),
        ]

    def __str__(self):
        return f"{self.component} {self.blood_group}: {self.units}"


# ---------------------------------------------------------------------- donors


class DonorQuerySet(TenantQuerySet):
    def search(self, term):
        term = (term or "").strip()
        if not term:
            return self.none()
        return self.filter(
            Q(number__icontains=term) | Q(full_name__icontains=term) | Q(phone__icontains=term)
        )

    def can_give(self, on=None):
        """Not deferred, and long enough since the last time. Age is checked on the day."""
        on = on or timezone.localdate()
        too_soon = Q(last_gave_on__gt=on - timedelta(days=GAP_DAYS[Gender.FEMALE])) & ~Q(gender=Gender.MALE)
        too_soon |= Q(last_gave_on__gt=on - timedelta(days=GAP_DAYS[Gender.MALE])) & Q(gender=Gender.MALE)
        return self.filter(never_again=False).exclude(deferred_until__gt=on).exclude(too_soon)


class Donor(NumberedModel):
    full_name = models.CharField(_("full name"), max_length=150)
    gender = models.CharField(_("gender"), max_length=10, choices=Gender.choices)
    date_of_birth = models.DateField(_("date of birth"))
    blood_group = models.CharField(
        _("blood group"),
        max_length=8,
        choices=BloodGroup.choices,
        default=BloodGroup.UNKNOWN,
        help_text=_("What they say it is. The laboratory's answer replaces it."),
    )
    phone = models.CharField(_("phone"), max_length=30)
    nid = EncryptedCharField(_("national ID"), max_length=30, blank=True)
    address = models.CharField(_("address"), max_length=250, blank=True)
    may_call = models.BooleanField(
        _("may be called"), default=True, help_text=_("They agreed to be rung when their group runs short.")
    )
    last_gave_on = models.DateField(_("last gave"), null=True, blank=True)
    deferred_until = models.DateField(_("not before"), null=True, blank=True)
    never_again = models.BooleanField(_("may never give"), default=False)
    deferral_reason = models.CharField(_("why"), max_length=200, blank=True)
    registered_by = user_key()

    objects = TenantManager.from_queryset(DonorQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["full_name"]
        verbose_name = _("donor")
        constraints = [unique_number("donor")]

    def __str__(self):
        return f"{self.full_name} ({self.number})"

    def get_absolute_url(self):
        return reverse("bloodbank:donor", args=[self.pk])

    def age_on(self, day):
        born = self.date_of_birth
        return day.year - born.year - ((day.month, day.day) < (born.month, born.day))

    @property
    def age(self):
        return self.age_on(timezone.localdate())

    @property
    def may_give_from(self):
        """The first day the gap and any deferral allow. None when there is no such day."""
        if self.never_again:
            return None
        days = [timezone.localdate()]
        if self.last_gave_on:
            days.append(self.last_gave_on + timedelta(days=GAP_DAYS.get(self.gender, GAP_OTHERWISE)))
        if self.deferred_until:
            days.append(self.deferred_until)
        return max(days)

    @property
    def status(self):
        if self.never_again:
            return "never"
        return "ready" if self.may_give_from <= timezone.localdate() else "waiting"

    def get_status_display(self):
        return {"never": _("May not give"), "ready": _("Can give"), "waiting": _("Not yet")}[self.status]

    @property
    def status_class(self):
        return {"never": "badge-danger", "ready": "badge-success", "waiting": "badge-muted"}[self.status]


class Camp(TenantOwnedModel):
    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="+")
    name = models.CharField(_("name"), max_length=120)
    place = models.CharField(_("place"), max_length=200)
    on_date = models.DateField(_("date"))
    organiser = models.CharField(_("organised with"), max_length=150, blank=True)
    contact = models.CharField(_("their contact"), max_length=120, blank=True)
    target = models.PositiveSmallIntegerField(_("bags hoped for"), null=True, blank=True)
    note = models.TextField(_("note"), blank=True)
    created_by = user_key()

    class Meta:
        ordering = ["-on_date", "-pk"]
        verbose_name = _("donation camp")

    def __str__(self):
        return f"{self.name}, {self.on_date:%d %b %Y}"

    def get_absolute_url(self):
        return reverse("bloodbank:camp", args=[self.pk])


class DonationKind(models.TextChoices):
    VOLUNTARY = "voluntary", _("Voluntary")
    REPLACEMENT = "replacement", _("Replacement, for a patient")


class DonationStatus(models.TextChoices):
    TAKEN = "taken", _("To be tested")
    CLEAR = "clear", _("Tests clear")
    REACTIVE = "reactive", _("Reactive")
    DISCARDED = "discarded", _("Discarded")


class Donation(NumberedModel):
    """One bag. Its number is on the bag and on everything made from it."""

    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="+")
    donor = models.ForeignKey(Donor, on_delete=models.PROTECT, related_name="donations")
    camp = models.ForeignKey(Camp, on_delete=models.PROTECT, null=True, blank=True, related_name="donations")
    kind = models.CharField(
        _("kind"), max_length=12, choices=DonationKind.choices, default=DonationKind.VOLUNTARY
    )
    for_patient = models.ForeignKey(
        "patients.Patient", on_delete=models.PROTECT, null=True, blank=True, related_name="blood_donations"
    )
    taken_at = models.DateTimeField(_("taken"), default=timezone.now)
    taken_by = user_key()
    volume = models.PositiveSmallIntegerField(
        _("volume (ml)"), default=450, validators=[MinValueValidator(100), MaxValueValidator(550)]
    )
    weight = models.DecimalField(_("weight (kg)"), max_digits=5, decimal_places=1)
    haemoglobin = models.DecimalField(_("haemoglobin (g/dL)"), max_digits=4, decimal_places=1)
    blood_pressure = models.CharField(_("blood pressure"), max_length=15, blank=True)
    note = models.CharField(_("note"), max_length=200, blank=True)

    #: Set by the laboratory, not by what the donor said.
    blood_group = models.CharField(_("blood group"), max_length=8, choices=GROUPS, blank=True)
    status = models.CharField(
        _("status"), max_length=10, choices=DonationStatus.choices, default=DonationStatus.TAKEN
    )
    discard_reason = models.CharField(_("why it was discarded"), max_length=200, blank=True)

    class Meta:
        ordering = ["-taken_at", "-pk"]
        verbose_name = _("donation")
        constraints = [unique_number("donation")]
        indexes = [models.Index(fields=["tenant", "status"])]

    def get_absolute_url(self):
        return reverse("bloodbank:donation", args=[self.pk])

    @property
    def status_class(self):
        return {
            DonationStatus.TAKEN: "badge-warning",
            DonationStatus.CLEAR: "badge-success",
            DonationStatus.REACTIVE: "badge-danger",
        }.get(self.status, "badge-muted")


class TestResult(models.TextChoices):
    CLEAR = "clear", _("Non-reactive")
    REACTIVE = "reactive", _("Reactive")


class Screening(TenantOwnedModel):
    """The five tests the Safe Blood Transfusion Act asks for, and the group."""

    #: field: (label, whether one reactive result means never again)
    TESTS = {
        "hiv": (_("HIV"), True),
        "hbsag": (_("Hepatitis B"), True),
        "hcv": (_("Hepatitis C"), True),
        "syphilis": (_("Syphilis"), False),
        "malaria": (_("Malaria"), False),
    }
    #: For the ones a person gets over.
    WAIT_DAYS = 365

    donation = models.OneToOneField(Donation, on_delete=models.PROTECT, related_name="screening")
    blood_group = models.CharField(_("blood group"), max_length=8, choices=GROUPS)
    hiv = models.CharField(_("HIV"), max_length=8, choices=TestResult.choices)
    hbsag = models.CharField(_("Hepatitis B"), max_length=8, choices=TestResult.choices)
    hcv = models.CharField(_("Hepatitis C"), max_length=8, choices=TestResult.choices)
    syphilis = models.CharField(_("Syphilis"), max_length=8, choices=TestResult.choices)
    malaria = models.CharField(_("Malaria"), max_length=8, choices=TestResult.choices)
    note = models.CharField(_("note"), max_length=200, blank=True)
    tested_at = models.DateTimeField(_("tested"), default=timezone.now)
    tested_by = user_key()

    class Meta:
        verbose_name = _("donation screening")

    def __str__(self):
        return f"{self.donation}"

    def reactive_to(self):
        return [name for name in self.TESTS if getattr(self, name) == TestResult.REACTIVE]

    def rows(self):
        return [
            (label, getattr(self, f"get_{name}_display")(), getattr(self, name) == TestResult.REACTIVE)
            for name, (label, _forever) in self.TESTS.items()
        ]


# ----------------------------------------------------------------------- stock


class UnitStatus(models.TextChoices):
    QUARANTINE = "quarantine", _("Waiting for tests")
    AVAILABLE = "available", _("Available")
    HELD = "held", _("Held for a patient")
    ISSUED = "issued", _("Issued")
    DISCARDED = "discarded", _("Discarded")


class UnitQuerySet(TenantQuerySet):
    def in_date(self, at=None):
        return self.filter(expires_on__gte=at or timezone.localdate())

    def available(self):
        return self.in_date().filter(status=UnitStatus.AVAILABLE)

    def in_the_fridge(self):
        return self.filter(status__in=[UnitStatus.QUARANTINE, UnitStatus.AVAILABLE, UnitStatus.HELD])

    def expired(self):
        """Past its date and still in the fridge, where somebody could pick it up."""
        return self.in_the_fridge().filter(expires_on__lt=timezone.localdate())

    def expiring(self, days=EXPIRING_DAYS):
        return self.in_date().filter(
            status__in=[UnitStatus.AVAILABLE, UnitStatus.HELD],
            expires_on__lte=timezone.localdate() + timedelta(days=days),
        )


class BloodUnit(NumberedModel):
    """One bag of one component, ours or brought in from another bank."""

    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="+")
    donation = models.ForeignKey(
        Donation, on_delete=models.PROTECT, null=True, blank=True, related_name="units"
    )
    came_from = models.CharField(
        _("came from"), max_length=120, blank=True, help_text=_("The other blood bank.")
    )
    their_number = models.CharField(_("number on their bag"), max_length=40, blank=True)
    component = models.ForeignKey(BloodComponent, on_delete=models.PROTECT, related_name="units")
    blood_group = models.CharField(_("group"), max_length=8, choices=GROUPS, blank=True)
    volume = models.PositiveSmallIntegerField(
        _("volume (ml)"), validators=[MinValueValidator(5), MaxValueValidator(600)]
    )
    collected_on = models.DateField(_("collected"), default=timezone.localdate)
    expires_on = models.DateField(_("use before the end of"))
    status = models.CharField(
        _("status"), max_length=10, choices=UnitStatus.choices, default=UnitStatus.QUARANTINE
    )
    discarded_at = models.DateTimeField(_("discarded"), null=True, blank=True)
    discarded_by = user_key()
    discard_reason = models.CharField(_("why"), max_length=200, blank=True)

    objects = TenantManager.from_queryset(UnitQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["expires_on", "pk"]
        verbose_name = _("blood unit")
        constraints = [unique_number("bloodunit")]
        indexes = [models.Index(fields=["tenant", "status", "blood_group"])]
        permissions = [("discard_bloodunit", "Can discard blood")]

    def __str__(self):
        return f"{self.number} {self.component.code} {self.blood_group}".strip()

    def get_absolute_url(self):
        return reverse("bloodbank:unit", args=[self.pk])

    @property
    def is_expired(self):
        return self.expires_on < timezone.localdate()

    @property
    def is_here(self):
        return self.status in (UnitStatus.QUARANTINE, UnitStatus.AVAILABLE, UnitStatus.HELD)

    @property
    def status_class(self):
        if self.is_here and self.is_expired:
            return "badge-danger"
        return {
            UnitStatus.QUARANTINE: "badge-warning",
            UnitStatus.AVAILABLE: "badge-success",
            UnitStatus.HELD: "badge-info",
        }.get(self.status, "badge-muted")

    def state(self):
        return _("Expired") if self.is_here and self.is_expired else self.get_status_display()


# -------------------------------------------------------------------- requests


class Urgency(models.TextChoices):
    ROUTINE = "routine", _("Routine")
    URGENT = "urgent", _("Urgent, today")
    EMERGENCY = "emergency", _("Emergency, now")


class RequestStatus(models.TextChoices):
    WAITING = "waiting", _("Waiting")
    DONE = "done", _("All given")
    CANCELLED = "cancelled", _("Cancelled")


class RequestQuerySet(TenantQuerySet):
    def waiting(self):
        return self.filter(status=RequestStatus.WAITING)

    def by_urgency(self):
        order = models.Case(
            models.When(urgency=Urgency.EMERGENCY, then=0),
            models.When(urgency=Urgency.URGENT, then=1),
            default=2,
        )
        return self.order_by(order, "needed_by", "pk")


class BloodRequest(NumberedModel):
    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="blood_requests")
    admission = models.ForeignKey(
        "ipd.Admission", on_delete=models.SET_NULL, null=True, blank=True, related_name="blood_requests"
    )
    component = models.ForeignKey(BloodComponent, on_delete=models.PROTECT, related_name="requests")
    units = models.PositiveSmallIntegerField(
        _("bags"), default=1, validators=[MinValueValidator(1), MaxValueValidator(40)]
    )
    urgency = models.CharField(_("how soon"), max_length=10, choices=Urgency.choices, default=Urgency.ROUTINE)
    needed_by = models.DateTimeField(_("needed by"), null=True, blank=True)
    reason = models.CharField(_("why it is needed"), max_length=200)
    #: From the patient's record when it was asked for, then from the laboratory.
    blood_group = models.CharField(
        _("patient's group"), max_length=8, choices=BloodGroup.choices, default=BloodGroup.UNKNOWN
    )
    group_tested_at = models.DateTimeField(_("group tested"), null=True, blank=True)
    asked_by = user_key()
    asked_at = models.DateTimeField(_("asked"), default=timezone.now)
    status = models.CharField(
        _("status"), max_length=10, choices=RequestStatus.choices, default=RequestStatus.WAITING
    )
    closed_at = models.DateTimeField(_("closed"), null=True, blank=True)
    cancel_reason = models.CharField(_("why it was cancelled"), max_length=200, blank=True)

    objects = TenantManager.from_queryset(RequestQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-asked_at", "-pk"]
        verbose_name = _("blood request")
        constraints = [unique_number("bloodrequest")]
        indexes = [models.Index(fields=["tenant", "status"])]

    def get_absolute_url(self):
        return reverse("bloodbank:request", args=[self.pk])

    @property
    def given(self):
        return self.issues.filter(returned_at__isnull=True).count()

    @property
    def status_class(self):
        if self.status == RequestStatus.WAITING:
            return "badge-danger" if self.urgency == Urgency.EMERGENCY else "badge-warning"
        return "badge-success" if self.status == RequestStatus.DONE else "badge-muted"

    @property
    def urgency_class(self):
        return {Urgency.EMERGENCY: "badge-danger", Urgency.URGENT: "badge-warning"}.get(
            self.urgency, "badge-muted"
        )


class MatchQuerySet(TenantQuerySet):
    def holding(self):
        """Compatible, and the unit is still waiting for this patient."""
        return self.filter(compatible=True, released_at__isnull=True, issue__isnull=True)


class CrossMatch(TenantOwnedModel):
    request = models.ForeignKey(BloodRequest, on_delete=models.PROTECT, related_name="matches")
    unit = models.ForeignKey(BloodUnit, on_delete=models.PROTECT, related_name="matches")
    compatible = models.BooleanField(_("compatible"))
    note = models.CharField(_("note"), max_length=200, blank=True)
    tested_at = models.DateTimeField(_("tested"), default=timezone.now)
    tested_by = user_key()
    released_at = models.DateTimeField(_("let go"), null=True, blank=True)

    objects = TenantManager.from_queryset(MatchQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-tested_at", "-pk"]
        verbose_name = _("cross-match")

    def __str__(self):
        return f"{self.request} / {self.unit}"

    @property
    def good_until(self):
        return self.tested_at + timedelta(hours=HOLD_HOURS)

    @property
    def is_stale(self):
        return self.good_until < timezone.now()


class IssueQuerySet(TenantQuerySet):
    def standing(self):
        """Not brought back. These are the ones that are charged for."""
        return self.filter(returned_at__isnull=True)


class BloodIssue(NumberedModel):
    """A unit handed to somebody from the ward. A returned one can be issued again."""

    request = models.ForeignKey(BloodRequest, on_delete=models.PROTECT, related_name="issues")
    unit = models.ForeignKey(BloodUnit, on_delete=models.PROTECT, related_name="issues")
    match = models.OneToOneField(
        CrossMatch, on_delete=models.PROTECT, null=True, blank=True, related_name="issue"
    )
    #: Given without waiting for the cross-match, on a doctor's word.
    unmatched_reason = models.CharField(_("why it could not wait"), max_length=200, blank=True)
    charge = amount_field(_("charge"))
    issued_at = models.DateTimeField(_("issued"), default=timezone.now)
    issued_by = user_key()
    taken_by = models.CharField(_("taken by"), max_length=120)

    returned_at = models.DateTimeField(_("brought back"), null=True, blank=True)
    returned_by = user_key()
    return_reason = models.CharField(_("why it came back"), max_length=200, blank=True)

    reaction = models.CharField(_("reaction"), max_length=250, blank=True)
    reaction_at = models.DateTimeField(_("reaction reported"), null=True, blank=True)
    reaction_by = user_key()

    objects = TenantManager.from_queryset(IssueQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-issued_at", "-pk"]
        verbose_name = _("blood issue")
        constraints = [
            unique_number("bloodissue"),
            models.UniqueConstraint(
                fields=["tenant", "unit"],
                condition=Q(returned_at__isnull=True),
                name="uniq_standing_issue_per_unit",
            ),
        ]
        permissions = [("report_bloodissue", "Can report a transfusion reaction")]

    def get_absolute_url(self):
        return reverse("bloodbank:issue", args=[self.pk])

    @property
    def status(self):
        if self.returned_at:
            return "returned"
        return "reaction" if self.reaction_at else "given"

    def get_status_display(self):
        return {"returned": _("Brought back"), "reaction": _("Reaction"), "given": _("Given")}[self.status]

    @property
    def status_class(self):
        return {"returned": "badge-muted", "reaction": "badge-danger", "given": "badge-success"}[self.status]
