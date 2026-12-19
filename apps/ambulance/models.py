"""Vehicles, the people who drive them, and where they have been.

A `Trip` starts as a booking, goes out with a vehicle and a driver, and comes home with a
distance and a charge. Fuel and upkeep are kept beside the trips, because together the
three say what an ambulance costs to run. `fleet.py` is the only thing that moves a trip
along.
"""

from datetime import timedelta
from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TenantManager, TenantOwnedModel, TenantQuerySet
from apps.core.numbered import ActiveQuerySet, NumberedModel, amount_field, unique_number, user_key

#: Start warning this long before a paper runs out.
PAPERS_DAYS = 30


def _ending(rows):
    """[(what, day, already over)] for every date that is close or past."""
    today = timezone.localdate()
    soon = today + timedelta(days=PAPERS_DAYS)
    return [(label, day, day < today) for label, day in rows if day and day <= soon]


class Driver(TenantOwnedModel):
    name = models.CharField(_("name"), max_length=120)
    phone = models.CharField(_("phone"), max_length=30)
    licence_no = models.CharField(_("licence number"), max_length=40)
    licence_until = models.DateField(_("licence valid until"), null=True, blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("driver")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "licence_no"], name="uniq_driver_licence_per_tenant"),
        ]

    def __str__(self):
        return self.name

    def papers(self):
        return _ending([(_("Licence"), self.licence_until)])


class AmbulanceKind(models.TextChoices):
    BASIC = "basic", _("Basic")
    ADVANCED = "advanced", _("Advanced life support")
    ICU = "icu", _("ICU on wheels")
    NEONATAL = "neonatal", _("Newborn")
    BODY = "body", _("Freezer van")


class Ambulance(TenantOwnedModel):
    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="ambulances")
    name = models.CharField(_("call sign"), max_length=40)
    plate = models.CharField(_("number plate"), max_length=40)
    kind = models.CharField(
        _("kind"), max_length=10, choices=AmbulanceKind.choices, default=AmbulanceKind.BASIC
    )
    driver = models.ForeignKey(
        Driver,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="vehicles",
        verbose_name=_("usual driver"),
    )
    odometer = models.PositiveIntegerField(_("odometer (km)"), default=0)
    base_fee = amount_field(_("charge for going out"))
    included_km = models.PositiveSmallIntegerField(_("km included in that"), default=0)
    per_km = amount_field(_("for each km after"))
    waiting_per_hour = amount_field(_("for each hour of waiting"))
    fitness_until = models.DateField(_("fitness certificate until"), null=True, blank=True)
    tax_until = models.DateField(_("tax token until"), null=True, blank=True)
    insurance_until = models.DateField(_("insurance until"), null=True, blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("ambulance")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "plate"], name="uniq_ambulance_plate_per_tenant"),
            models.UniqueConstraint(fields=["tenant", "name"], name="uniq_ambulance_name_per_tenant"),
        ]

    def __str__(self):
        return f"{self.name} ({self.plate})"

    def get_absolute_url(self):
        return reverse("ambulance:vehicle", args=[self.pk])

    def papers(self):
        return _ending(
            [
                (_("Fitness certificate"), self.fitness_until),
                (_("Tax token"), self.tax_until),
                (_("Insurance"), self.insurance_until),
            ]
        )


class TripKind(models.TextChoices):
    PICKUP = "pickup", _("Bring somebody in")
    TRANSFER = "transfer", _("To or from another hospital")
    HOME = "home", _("Take somebody home")
    BODY = "body", _("Carry a body")
    STANDBY = "standby", _("Stand by at an event")


class TripStatus(models.TextChoices):
    BOOKED = "booked", _("Booked")
    OUT = "out", _("Out")
    DONE = "done", _("Back")
    CANCELLED = "cancelled", _("Cancelled")


class TripQuerySet(TenantQuerySet):
    def open(self):
        return self.filter(status__in=[TripStatus.BOOKED, TripStatus.OUT])

    def done(self):
        return self.filter(status=TripStatus.DONE)

    def nobody_to_charge(self):
        """Money that will never be asked for until somebody says who the patient was."""
        return self.done().filter(charge__gt=0, patient__isnull=True)


class Trip(NumberedModel):
    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(_("what for"), max_length=10, choices=TripKind.choices, default=TripKind.PICKUP)
    is_urgent = models.BooleanField(_("urgent"), default=False)
    patient = models.ForeignKey(
        "patients.Patient", on_delete=models.PROTECT, null=True, blank=True, related_name="ambulance_trips"
    )
    caller = models.CharField(_("who called"), max_length=120)
    caller_phone = models.CharField(_("their phone"), max_length=30)
    from_place = models.CharField(_("from"), max_length=200)
    to_place = models.CharField(_("to"), max_length=200)
    wanted_at = models.DateTimeField(_("when"), default=timezone.now)
    minutes = models.PositiveSmallIntegerField(
        _("expected to take (minutes)"),
        default=60,
        validators=[MinValueValidator(5), MaxValueValidator(4320)],
    )
    note = models.CharField(_("note"), max_length=250, blank=True)
    status = models.CharField(
        _("status"), max_length=10, choices=TripStatus.choices, default=TripStatus.BOOKED
    )
    booked_by = user_key()

    ambulance = models.ForeignKey(
        Ambulance, on_delete=models.PROTECT, null=True, blank=True, related_name="trips"
    )
    driver = models.ForeignKey(Driver, on_delete=models.PROTECT, null=True, blank=True, related_name="trips")
    attendant = models.CharField(_("nurse or helper with them"), max_length=120, blank=True)

    sent_at = models.DateTimeField(_("left"), null=True, blank=True)
    reached_at = models.DateTimeField(_("reached them"), null=True, blank=True)
    back_at = models.DateTimeField(_("back"), null=True, blank=True)
    km_out = models.PositiveIntegerField(_("odometer out"), null=True, blank=True)
    km_in = models.PositiveIntegerField(_("odometer in"), null=True, blank=True)
    waiting_minutes = models.PositiveSmallIntegerField(_("waiting (minutes)"), default=0)
    charge = amount_field(_("charge"))
    charge_note = models.CharField(_("why that charge"), max_length=200, blank=True)
    closed_by = user_key()
    cancel_reason = models.CharField(_("why it was cancelled"), max_length=200, blank=True)

    objects = TenantManager.from_queryset(TripQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-wanted_at", "-pk"]
        verbose_name = _("ambulance trip")
        constraints = [unique_number("ambulancetrip")]
        indexes = [models.Index(fields=["tenant", "status", "wanted_at"])]
        permissions = [
            ("dispatch_trip", "Can send ambulances out and bring them back"),
            ("report_trip", "Can see what the ambulances cost and earn"),
        ]

    def get_absolute_url(self):
        return reverse("ambulance:trip", args=[self.pk])

    @property
    def ends_at(self):
        return (self.sent_at or self.wanted_at) + timedelta(minutes=self.minutes)

    @property
    def distance(self):
        return self.km_in - self.km_out if self.km_in is not None and self.km_out is not None else None

    @property
    def is_late(self):
        return self.status == TripStatus.BOOKED and self.wanted_at < timezone.now()

    @property
    def status_class(self):
        if self.is_late:
            return "badge-danger"
        return {
            TripStatus.BOOKED: "badge-info",
            TripStatus.OUT: "badge-warning",
            TripStatus.DONE: "badge-success",
        }.get(self.status, "badge-muted")


class FuelFill(TenantOwnedModel):
    ambulance = models.ForeignKey(Ambulance, on_delete=models.PROTECT, related_name="fuel")
    driver = models.ForeignKey(Driver, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    filled_on = models.DateField(_("date"), default=timezone.localdate)
    litres = models.DecimalField(
        _("litres"), max_digits=7, decimal_places=2, validators=[MinValueValidator(Decimal("0.1"))]
    )
    amount = amount_field(_("paid"))
    odometer = models.PositiveIntegerField(_("odometer (km)"))
    receipt_no = models.CharField(_("receipt number"), max_length=40, blank=True)
    added_by = user_key()

    class Meta:
        ordering = ["-filled_on", "-pk"]
        verbose_name = _("fuel")

    def __str__(self):
        return f"{self.ambulance}: {self.litres} l"


class UpkeepKind(models.TextChoices):
    SERVICE = "service", _("Service")
    REPAIR = "repair", _("Repair")
    TYRES = "tyres", _("Tyres or battery")
    ACCIDENT = "accident", _("After an accident")
    PAPERS = "papers", _("Papers and tests")


class Upkeep(TenantOwnedModel):
    """Time in the garage. Until it is finished the vehicle cannot be sent out."""

    ambulance = models.ForeignKey(Ambulance, on_delete=models.PROTECT, related_name="upkeep")
    kind = models.CharField(_("kind"), max_length=10, choices=UpkeepKind.choices, default=UpkeepKind.SERVICE)
    what = models.CharField(_("what is wrong, or what is due"), max_length=200)
    garage = models.CharField(_("where"), max_length=120, blank=True)
    started_on = models.DateField(_("off the road from"), default=timezone.localdate)
    finished_on = models.DateField(_("back on the road"), null=True, blank=True)
    done = models.CharField(_("what was done"), max_length=250, blank=True)
    cost = amount_field(_("cost"))
    next_on = models.DateField(_("next service by"), null=True, blank=True)
    next_km = models.PositiveIntegerField(_("or at (km)"), null=True, blank=True)
    added_by = user_key()

    class Meta:
        ordering = ["-started_on", "-pk"]
        verbose_name = _("ambulance upkeep")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "ambulance"],
                condition=models.Q(finished_on__isnull=True),
                name="uniq_open_upkeep_per_ambulance",
            ),
        ]

    def __str__(self):
        return f"{self.ambulance}: {self.what}"
