"""Phase 8 -- doctors, their availability, and the duty roster.

Three decisions worth stating:

**A doctor's fee lives on the doctor.** Phase 6 established that a service price has
exactly one home, the per-branch price list. A consultation fee is not that: it belongs
to the person, varies between two doctors holding the same clinic, and changes when
they renegotiate. So it sits here, and the catalogue holds the *service* it is billed
against. One rule, two homes, each for a different kind of thing.

**Availability is a weekly pattern, not a list of slots.** Storing every future slot as
a row means a nightly job to top them up and a migration every time a doctor changes
their hours. The pattern plus the exceptions (leave) is the truth; slots are computed
from it on demand -- see `apps/appointments/slots.py`.

**Leave is stored as whole-day or part-day, never as "deleted availability".** A
cancelled clinic is a fact about a day, and the reason matters when a patient asks why
their appointment moved.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core import uploads
from apps.core.models import (
    SoftDeleteMixin,
    TenantManager,
    TenantOwnedModel,
    TenantQuerySet,
)
from apps.core.storage import tenant_upload_to


class ActiveQuerySet(TenantQuerySet):
    """`.active()` on top of the fail-closed tenant filter.

    It must extend `TenantQuerySet`, and the managers below must be `TenantManager`:
    assigning a plain `models.Manager` silently removes the tenant scoping, which is
    the one thing in this project that is never optional.
    """

    def active(self):
        return self.filter(is_active=True)


class Weekday(models.IntegerChoices):
    """Monday is 0, matching `date.weekday()` so no translation table is needed."""

    MONDAY = 0, _("Monday")
    TUESDAY = 1, _("Tuesday")
    WEDNESDAY = 2, _("Wednesday")
    THURSDAY = 3, _("Thursday")
    FRIDAY = 4, _("Friday")
    SATURDAY = 5, _("Saturday")
    SUNDAY = 6, _("Sunday")


class LeaveKind(models.TextChoices):
    LEAVE = "leave", _("On leave")
    CONFERENCE = "conference", _("Conference or training")
    SURGERY = "surgery", _("In theatre")
    PERSONAL = "personal", _("Personal")
    OTHER = "other", _("Other")


class CommissionBasis(models.TextChoices):
    CONSULTATION = "consultation", _("Consultations they give")
    REFERRAL = "referral", _("Work they refer")
    SERVICE = "service", _("A particular service")


class CommissionMethod(models.TextChoices):
    PERCENT = "percent", _("Percentage of the fee")
    FLAT = "flat", _("Flat amount")


class Speciality(TenantOwnedModel):
    """Cardiology, paediatrics, and so on.

    Registered with the Phase 6 master-data registry, so it gets a list, a form, bulk
    import and export without a line of view code -- see `masters_specs.py`.
    """

    name = models.CharField(_("name"), max_length=100)
    code = models.CharField(_("code"), max_length=12)
    description = models.CharField(_("description"), max_length=250, blank=True)
    is_active = models.BooleanField(_("in use"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("speciality")
        verbose_name_plural = _("specialities")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_speciality_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class DoctorQuerySet(ActiveQuerySet):
    def alive(self):
        return self.filter(is_deleted=False)

    def usable(self):
        return self.alive().active()

    def bookable(self):
        """Doctors a receptionist may book: in use, not deleted, taking appointments."""
        return self.usable().filter(takes_appointments=True)


class Doctor(SoftDeleteMixin, TenantOwnedModel):
    user = models.OneToOneField(
        "accounts.User",
        on_delete=models.CASCADE,
        related_name="doctor",
        verbose_name=_("user account"),
    )
    code = models.CharField(
        _("doctor code"), max_length=20, blank=True, help_text=_("Shown on prescriptions and rotas.")
    )
    registration_no = models.CharField(
        _("BMDC registration"),
        max_length=40,
        blank=True,
        help_text=_("The medical council number. Printed on every prescription."),
    )
    department = models.ForeignKey(
        "masters.Department",
        on_delete=models.PROTECT,
        related_name="doctors",
        null=True,
        blank=True,
        verbose_name=_("department"),
    )
    designation = models.ForeignKey(
        "masters.Designation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="doctors",
        verbose_name=_("designation"),
    )
    specialities = models.ManyToManyField(
        Speciality, blank=True, related_name="doctors", verbose_name=_("specialities")
    )
    qualifications = models.CharField(
        _("qualifications"), max_length=200, blank=True, help_text=_("e.g. MBBS, FCPS (Medicine)")
    )
    experience_years = models.PositiveSmallIntegerField(_("years in practice"), default=0)

    # --- fees -------------------------------------------------------------
    consultation_fee = models.DecimalField(
        _("new consultation"), max_digits=10, decimal_places=2, default=Decimal("0.00")
    )
    followup_fee = models.DecimalField(
        _("follow-up"), max_digits=10, decimal_places=2, default=Decimal("0.00")
    )
    emergency_fee = models.DecimalField(
        _("emergency"), max_digits=10, decimal_places=2, default=Decimal("0.00")
    )
    ward_visit_fee = models.DecimalField(
        _("ward visit"),
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text=_("Charged to an inpatient once a day, for each day they are seen."),
    )
    followup_days = models.PositiveSmallIntegerField(
        _("follow-up window (days)"),
        default=15,
        help_text=_("A return visit inside this many days is charged at the follow-up fee."),
    )

    # --- booking ----------------------------------------------------------
    takes_appointments = models.BooleanField(_("takes appointments"), default=True)
    slot_minutes = models.PositiveSmallIntegerField(
        _("minutes per patient"),
        default=15,
        validators=[MinValueValidator(5), MaxValueValidator(240)],
    )
    buffer_minutes = models.PositiveSmallIntegerField(
        _("gap between patients"),
        default=0,
        help_text=_("Breathing room after each appointment."),
        validators=[MaxValueValidator(60)],
    )
    max_per_slot = models.PositiveSmallIntegerField(
        _("patients per slot"),
        default=1,
        help_text=_("Above one, the clinic is overbooked on purpose -- common for busy OPDs."),
        validators=[MinValueValidator(1), MaxValueValidator(20)],
    )

    # --- the portal -------------------------------------------------------
    show_on_website = models.BooleanField(_("show on the public site"), default=False)
    bio = models.TextField(_("about"), blank=True)
    photo = models.ImageField(
        _("photo"), upload_to=tenant_upload_to("doctors"), blank=True, validators=[uploads.check_image]
    )
    signature = models.ImageField(
        _("signature"), upload_to=tenant_upload_to("doctors"), blank=True, validators=[uploads.check_image]
    )

    is_active = models.BooleanField(_("currently practising here"), default=True)

    objects = TenantManager.from_queryset(DoctorQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["user__full_name"]
        verbose_name = _("doctor")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "code"],
                condition=models.Q(code__gt=""),
                name="uniq_doctor_code_per_tenant",
            ),
        ]

    def __str__(self):
        return self.display_name

    def get_absolute_url(self):
        return reverse("staff:doctor_detail", kwargs={"pk": self.pk})

    @property
    def display_name(self):
        name = self.user.full_name if self.user_id else ""
        return name if name.lower().startswith("dr") else f"Dr. {name}".strip()

    @property
    def speciality_names(self):
        return ", ".join(s.name for s in self.specialities.all())

    @property
    def step_minutes(self):
        """How far apart two slots start. The buffer sits inside the step, not beside it."""
        return self.slot_minutes + self.buffer_minutes

    def fee_for(self, kind="consultation"):
        return {
            "consultation": self.consultation_fee,
            "followup": self.followup_fee,
            "emergency": self.emergency_fee,
        }.get(kind, self.consultation_fee)

    def is_on_leave(self, when):
        """True if `when` (a date or datetime) falls inside recorded time off."""
        return self.leaves.covering(when).exists()


class Availability(TenantOwnedModel):
    """One weekly session: "Dr Karim, Tuesdays 17:00-20:00, main branch"."""

    doctor = models.ForeignKey(Doctor, on_delete=models.CASCADE, related_name="availability")
    branch = models.ForeignKey("masters.Branch", on_delete=models.CASCADE, related_name="doctor_availability")
    weekday = models.PositiveSmallIntegerField(_("day"), choices=Weekday.choices)
    starts_at = models.TimeField(_("from"))
    ends_at = models.TimeField(_("until"))
    #: Overrides the doctor's own settings for this session only. A Friday evening
    #: clinic is often run faster than a weekday morning one.
    slot_minutes = models.PositiveSmallIntegerField(_("minutes per patient"), null=True, blank=True)
    max_per_slot = models.PositiveSmallIntegerField(_("patients per slot"), null=True, blank=True)
    valid_from = models.DateField(_("in effect from"), null=True, blank=True)
    valid_to = models.DateField(_("in effect until"), null=True, blank=True)
    is_active = models.BooleanField(_("in use"), default=True)
    note = models.CharField(_("note"), max_length=120, blank=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["weekday", "starts_at"]
        verbose_name = _("availability")
        verbose_name_plural = _("availability")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "doctor", "branch", "weekday", "starts_at"],
                name="uniq_availability_session",
            ),
        ]

    def __str__(self):
        return f"{self.get_weekday_display()} {self.starts_at:%H:%M}-{self.ends_at:%H:%M}"

    def clean(self):
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            # A clinic that runs past midnight is not a thing; an OPD session that
            # claims to is a typo, and silently accepting it produces zero slots.
            raise ValidationError({"ends_at": _("The session must end after it starts.")})
        if self.valid_from and self.valid_to and self.valid_to < self.valid_from:
            raise ValidationError({"valid_to": _("That is before the start date.")})

    @property
    def effective_slot_minutes(self):
        return self.slot_minutes or self.doctor.slot_minutes

    @property
    def effective_max_per_slot(self):
        return self.max_per_slot or self.doctor.max_per_slot

    def applies_on(self, day):
        if not self.is_active or day.weekday() != self.weekday:
            return False
        if self.valid_from and day < self.valid_from:
            return False
        if self.valid_to and day > self.valid_to:
            return False
        return True

    def window_on(self, day):
        """The session's start and end as aware datetimes on `day`."""
        tz = timezone.get_current_timezone()
        return (
            timezone.make_aware(datetime.combine(day, self.starts_at), tz),
            timezone.make_aware(datetime.combine(day, self.ends_at), tz),
        )


class LeaveQuerySet(TenantQuerySet):
    def covering(self, when):
        """Leave that covers a date or an exact moment."""
        if isinstance(when, datetime):
            day = timezone.localtime(when).date() if timezone.is_aware(when) else when.date()
            moment = timezone.localtime(when).time() if timezone.is_aware(when) else when.time()
        else:
            day, moment = when, None

        spanning = self.filter(from_date__lte=day, to_date__gte=day)
        if moment is None:
            return spanning
        # A part-day absence only blocks the hours it names; a whole-day one blocks
        # everything, which is why `starts_at` being null has to mean "all day".
        return spanning.filter(
            models.Q(starts_at__isnull=True) | models.Q(starts_at__lte=moment, ends_at__gte=moment)
        )


class Leave(TenantOwnedModel):
    doctor = models.ForeignKey(Doctor, on_delete=models.CASCADE, related_name="leaves")
    from_date = models.DateField(_("from"))
    to_date = models.DateField(_("until"))
    #: Null means the whole day. Set both for "away between 14:00 and 16:00".
    starts_at = models.TimeField(_("from time"), null=True, blank=True)
    ends_at = models.TimeField(_("until time"), null=True, blank=True)
    kind = models.CharField(_("reason"), max_length=12, choices=LeaveKind.choices, default=LeaveKind.LEAVE)
    note = models.CharField(_("note"), max_length=200, blank=True)
    recorded_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    objects = TenantManager.from_queryset(LeaveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-from_date"]
        verbose_name = _("time off")
        verbose_name_plural = _("time off")

    def __str__(self):
        return f"{self.doctor.display_name}: {self.from_date} to {self.to_date}"

    def clean(self):
        if self.from_date and self.to_date and self.to_date < self.from_date:
            raise ValidationError({"to_date": _("That is before the first day.")})
        if bool(self.starts_at) != bool(self.ends_at):
            raise ValidationError(
                {"ends_at": _("Give both times for a part-day absence, or neither for the whole day.")}
            )
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValidationError({"ends_at": _("That is before the start time.")})

    @property
    def is_whole_day(self):
        return self.starts_at is None

    @property
    def days(self):
        return (self.to_date - self.from_date).days + 1


class RosterEntry(TenantOwnedModel):
    """Who is on duty, where, on which shift.

    Covers nurses and technicians as much as doctors, which is why it points at a user
    rather than at `Doctor`: a ward rota that could not include its nurses would be a
    rota of very little use.
    """

    user = models.ForeignKey("accounts.User", on_delete=models.CASCADE, related_name="roster_entries")
    branch = models.ForeignKey("masters.Branch", on_delete=models.CASCADE, related_name="roster_entries")
    department = models.ForeignKey(
        "masters.Department", on_delete=models.SET_NULL, null=True, blank=True, related_name="roster_entries"
    )
    shift = models.ForeignKey("masters.Shift", on_delete=models.PROTECT, related_name="roster_entries")
    on_date = models.DateField(_("date"))
    note = models.CharField(_("note"), max_length=120, blank=True)

    class Meta:
        ordering = ["on_date", "shift__starts_at"]
        verbose_name = _("roster entry")
        verbose_name_plural = _("duty roster")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "user", "on_date", "shift"], name="uniq_roster_per_person_shift"
            ),
        ]
        indexes = [models.Index(fields=["tenant", "on_date"])]

    def __str__(self):
        return f"{self.user.full_name} {self.on_date} {self.shift.name}"


class CommissionRule(TenantOwnedModel):
    """What a doctor earns on work they give or refer.

    Kept as rules rather than a single percentage because the real arrangements are
    not uniform: a consultant may take 60% of their own consultations, 10% of the lab
    work they refer, and a flat amount per surgery.
    """

    doctor = models.ForeignKey(Doctor, on_delete=models.CASCADE, related_name="commission_rules")
    basis = models.CharField(
        _("applies to"), max_length=14, choices=CommissionBasis.choices, default=CommissionBasis.CONSULTATION
    )
    service = models.ForeignKey(
        "masters.Service",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="commission_rules",
        help_text=_("Only for a rule about one particular service."),
    )
    method = models.CharField(
        _("worked out as"), max_length=8, choices=CommissionMethod.choices, default=CommissionMethod.PERCENT
    )
    value = models.DecimalField(_("percentage or amount"), max_digits=10, decimal_places=2)
    valid_from = models.DateField(_("in effect from"), default=date.today)
    valid_to = models.DateField(_("in effect until"), null=True, blank=True)
    is_active = models.BooleanField(_("in use"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["doctor__user__full_name", "basis"]
        verbose_name = _("commission rule")

    def __str__(self):
        unit = "%" if self.method == CommissionMethod.PERCENT else ""
        return f"{self.get_basis_display()}: {self.value}{unit}"

    def clean(self):
        if self.basis == CommissionBasis.SERVICE and not self.service_id:
            raise ValidationError({"service": _("Say which service this rule is about.")})
        if self.method == CommissionMethod.PERCENT and not (0 <= self.value <= 100):
            raise ValidationError({"value": _("A percentage has to be between 0 and 100.")})

    def applies_on(self, day=None):
        day = day or timezone.localdate()
        if not self.is_active or day < self.valid_from:
            return False
        return self.valid_to is None or day <= self.valid_to

    def amount_on(self, gross):
        """What the doctor earns from a gross amount under this rule."""
        if self.method == CommissionMethod.FLAT:
            return self.value
        return (Decimal(gross) * self.value / Decimal("100")).quantize(Decimal("0.01"))


def slot_starts(window_start, window_end, step_minutes, slot_minutes):
    """Every slot start between two moments. Shared by the roster and the slot engine.

    A slot that would run past the end of the session is not offered: a clinic that
    closes at 20:00 should not be taking a 19:55 booking for a 15-minute consultation.
    """
    out, cursor = [], window_start
    step = timedelta(minutes=step_minutes)
    length = timedelta(minutes=slot_minutes)
    while cursor + length <= window_end:
        out.append(cursor)
        cursor += step
    return out


def combine(day, moment):
    """A local-aware datetime from a date and a time."""
    if isinstance(moment, time):
        return timezone.make_aware(datetime.combine(day, moment), timezone.get_current_timezone())
    return moment
