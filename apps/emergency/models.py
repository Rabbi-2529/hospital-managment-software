"""The emergency department.

Somebody can arrive without a name, and treatment does not wait for one. So a visit
needs a patient record but almost nothing on it: `register` makes a provisional one, and
reception completes it when somebody knows who they are.

Triage is kept as a history. A patient triaged green who turns red two hours later is
the one thing a department must be able to see afterwards.
"""

from datetime import timedelta

from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TenantManager, TenantOwnedModel, TenantQuerySet
from apps.ipd.models import SignedDocument


def _user(**kwargs):
    return models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+", **kwargs
    )


class Level(models.IntegerChoices):
    """The five levels of the Emergency Severity Index."""

    RESUSCITATION = 1, _("1 Resuscitation")
    EMERGENT = 2, _("2 Very urgent")
    URGENT = 3, _("3 Urgent")
    LESS_URGENT = 4, _("4 Less urgent")
    NON_URGENT = 5, _("5 Not urgent")


#: Minutes each level may wait for a doctor. Targets, not part of the index itself.
TARGET_MINUTES = {1: 0, 2: 10, 3: 30, 4: 60, 5: 120}

#: What each level means, in the words on the triage form.
LEVEL_HINTS = {
    1: _("Dying now: not breathing, no pulse, unresponsive"),
    2: _("Could die or lose a limb: chest pain, stroke, confused, severe pain"),
    3: _("Stable, will need two or more tests or treatments"),
    4: _("Stable, will need one"),
    5: _("Needs none: a prescription, a dressing change"),
}


class Arrival(models.TextChoices):
    WALKED = "walked", _("Walked in")
    CARRIED = "carried", _("Brought by family or public")
    AMBULANCE = "ambulance", _("Ambulance")
    POLICE = "police", _("Police")
    REFERRED = "referred", _("Sent by another hospital")


class Disposition(models.TextChoices):
    DISCHARGED = "discharged", _("Sent home")
    ADMITTED = "admitted", _("Admitted")
    REFERRED = "referred", _("Sent to another hospital")
    AGAINST_ADVICE = "lama", _("Left against advice")
    UNSEEN = "unseen", _("Left before being seen")
    DIED = "died", _("Died here")
    BROUGHT_DEAD = "brought_dead", _("Brought dead")


class VisitQuerySet(TenantQuerySet):
    def here(self):
        return self.filter(disposition="")

    def waiting_for_doctor(self):
        return self.here().filter(seen_at__isnull=True)


class EmergencyVisit(TenantOwnedModel):
    number = models.CharField(_("number"), max_length=30, blank=True)
    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="emergency_visits")
    arrived_at = models.DateTimeField(_("arrived"), default=timezone.now)
    arrival = models.CharField(
        _("how they came"), max_length=10, choices=Arrival.choices, default=Arrival.WALKED
    )
    ambulance_no = models.CharField(
        _("ambulance"), max_length=40, blank=True, help_text=_("Number plate or call sign.")
    )
    brought_by = models.CharField(_("brought by"), max_length=150, blank=True)
    brought_by_phone = models.CharField(_("their phone"), max_length=30, blank=True)
    complaint = models.CharField(_("what is wrong"), max_length=250)
    place = models.CharField(
        _("where they are"), max_length=40, blank=True, help_text=_("Bay 3, resuscitation, corridor.")
    )

    #: The current level. Every change of it is a `Triage` row.
    level = models.PositiveSmallIntegerField(_("level"), choices=Level.choices, null=True, blank=True)
    triaged_at = models.DateTimeField(_("triaged"), null=True, blank=True)
    doctor = models.ForeignKey(
        "staff.Doctor", on_delete=models.PROTECT, null=True, blank=True, related_name="emergency_visits"
    )
    seen_at = models.DateTimeField(_("seen by a doctor"), null=True, blank=True)
    #: The doctor's emergency fee on the day, so a later fee does not change this bill.
    fee = models.DecimalField(_("fee"), max_digits=10, decimal_places=2, default=0)
    consultation = models.ForeignKey(
        "emr.Consultation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    is_mlc = models.BooleanField(
        _("medico-legal"),
        default=False,
        help_text=_("An injury, poisoning or death the police must know of."),
    )

    disposition = models.CharField(_("outcome"), max_length=12, choices=Disposition.choices, blank=True)
    left_at = models.DateTimeField(_("left"), null=True, blank=True)
    left_note = models.CharField(_("advice, or where to"), max_length=250, blank=True)
    closed_by = _user()
    admission = models.OneToOneField(
        "ipd.Admission", on_delete=models.SET_NULL, null=True, blank=True, related_name="emergency_visit"
    )
    registered_by = _user()

    objects = TenantManager.from_queryset(VisitQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-arrived_at", "-pk"]
        verbose_name = _("emergency visit")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "number"], condition=Q(number__gt=""), name="uniq_ervisit_number_per_tenant"
            ),
        ]
        indexes = [models.Index(fields=["tenant", "disposition", "level"])]
        permissions = [("triage_emergencyvisit", "Can triage in emergency")]

    def __str__(self):
        return self.number

    @property
    def is_here(self):
        return not self.disposition

    @property
    def level_class(self):
        return f"esi esi-{self.level}" if self.level else "esi esi-none"

    @property
    def minutes_here(self):
        return int(((self.left_at or timezone.now()) - self.arrived_at) / timedelta(minutes=1))

    @property
    def waited(self):
        """Minutes from arriving to being seen, or until now."""
        until = self.seen_at or self.left_at or timezone.now()
        return max(int((until - self.arrived_at) / timedelta(minutes=1)), 0)

    @property
    def is_overdue(self):
        """Still waiting for a doctor, for longer than their level allows."""
        if not self.is_here or self.seen_at or self.level is None:
            return False
        return self.waited > TARGET_MINUTES[self.level]


class Triage(TenantOwnedModel):
    """One look at how ill somebody is. Never changed: looking again adds another."""

    visit = models.ForeignKey(EmergencyVisit, on_delete=models.CASCADE, related_name="triages")
    level = models.PositiveSmallIntegerField(_("level"), choices=Level.choices)
    reason = models.CharField(_("why"), max_length=250, blank=True)
    triaged_at = models.DateTimeField(_("when"), default=timezone.now)
    triaged_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-triaged_at", "-pk"]
        verbose_name = _("triage")

    def __str__(self):
        return f"{self.visit.number}: {self.level}"


class EmergencyNote(TenantOwnedModel):
    """What was found or done, as it happened."""

    visit = models.ForeignKey(EmergencyVisit, on_delete=models.CASCADE, related_name="notes")
    note = models.TextField(_("note"))
    written_at = models.DateTimeField(_("written"), default=timezone.now)
    written_by = _user()

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-written_at", "-pk"]
        verbose_name = _("emergency note")

    def __str__(self):
        return self.note[:60]


class CaseKind(models.TextChoices):
    ROAD = "road", _("Road accident")
    ASSAULT = "assault", _("Assault")
    WEAPON = "weapon", _("Stab or gunshot")
    BURN = "burn", _("Burns")
    POISON = "poison", _("Poisoning or overdose")
    SELF_HARM = "self_harm", _("Self-harm")
    SEXUAL = "sexual", _("Sexual assault")
    WORK = "work", _("Accident at work")
    FALL = "fall", _("Fall or other injury")
    UNKNOWN = "unknown", _("Found unconscious")
    DEAD = "dead", _("Brought dead")
    OTHER = "other", _("Other")


class MedicoLegalCase(SignedDocument):
    """What a court may read years from now. The medical part locks when it is signed;
    the police part stays open, because the diary number often comes the next day."""

    MEDICAL = (
        "kind",
        "happened_at",
        "happened_where",
        "told_by",
        "account",
        "injuries",
        "opinion",
        "samples",
    )
    POLICE = ("police_station", "diary_no", "informed_at", "officer_name", "officer_badge", "officer_phone")

    number = models.CharField(_("number"), max_length=30, blank=True)
    visit = models.OneToOneField(EmergencyVisit, on_delete=models.PROTECT, related_name="case")
    kind = models.CharField(_("what kind"), max_length=10, choices=CaseKind.choices)
    happened_at = models.DateTimeField(_("when it happened"), null=True, blank=True)
    happened_where = models.CharField(_("where"), max_length=200, blank=True)
    told_by = models.CharField(
        _("told by"), max_length=150, blank=True, help_text=_("Who gave the account, and who they are.")
    )
    account = models.TextField(_("what they said happened"), help_text=_("In their words."))
    injuries = models.TextField(
        _("injuries found"), help_text=_("Each one: where, what kind, how big, how old it looks.")
    )
    opinion = models.TextField(
        _("opinion"), blank=True, help_text=_("Simple or grievous, and what could have caused it.")
    )
    samples = models.CharField(_("samples and clothing kept"), max_length=250, blank=True)

    police_station = models.CharField(_("police station"), max_length=120, blank=True)
    diary_no = models.CharField(_("GD or case number"), max_length=60, blank=True)
    informed_at = models.DateTimeField(_("police told"), null=True, blank=True)
    officer_name = models.CharField(_("officer"), max_length=120, blank=True)
    officer_badge = models.CharField(_("rank and number"), max_length=60, blank=True)
    officer_phone = models.CharField(_("officer's phone"), max_length=30, blank=True)

    objects = TenantManager.from_queryset(TenantQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-pk"]
        verbose_name = _("medico-legal case")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "number"], condition=Q(number__gt=""), name="uniq_mlc_number_per_tenant"
            ),
        ]

    def __str__(self):
        return self.number

    @property
    def police_informed(self):
        return bool(self.police_station and self.informed_at)
