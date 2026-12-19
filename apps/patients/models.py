"""Phase 7 -- the patient record.

The patient is the spine of everything clinical that follows, so a few decisions here
are worth stating plainly.

**Age is stored as a date of birth, with a flag.** Plenty of people arriving at a
hospital in Bangladesh do not know their date of birth, and a system that insists on
one gets 01/01/1980 typed into it a thousand times. So when only an age is known the
record keeps a derived date of birth and sets `dob_is_estimated`, which means age
arithmetic works everywhere without a second code path, and anyone reading the record
can see the difference.

**Nothing about a patient is hard-deleted.** A patient is soft-deleted, and a merged
duplicate is kept as a redirect to the record that survived, because somebody will
look for the old MRN and deserves an answer better than "not found".
"""

from datetime import timedelta

from django.core.validators import MinLengthValidator, RegexValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core import uploads
from apps.core.choices import Gender
from apps.core.crypto import EncryptedCharField, digest
from apps.core.models import (
    SoftDeleteMixin,
    TenantManager,
    TenantOwnedModel,
    TenantQuerySet,
)
from apps.core.storage import tenant_upload_to

DAYS_IN_YEAR = 365.2425


class BloodGroup(models.TextChoices):
    A_POS = "A+", "A+"
    A_NEG = "A-", "A-"
    B_POS = "B+", "B+"
    B_NEG = "B-", "B-"
    AB_POS = "AB+", "AB+"
    AB_NEG = "AB-", "AB-"
    O_POS = "O+", "O+"
    O_NEG = "O-", "O-"
    UNKNOWN = "unknown", _("Not known")


class MaritalStatus(models.TextChoices):
    SINGLE = "single", _("Single")
    MARRIED = "married", _("Married")
    WIDOWED = "widowed", _("Widowed")
    DIVORCED = "divorced", _("Divorced")
    UNKNOWN = "unknown", _("Not stated")


class AllergyKind(models.TextChoices):
    DRUG = "drug", _("Medicine")
    FOOD = "food", _("Food")
    ENVIRONMENT = "environment", _("Environmental")
    OTHER = "other", _("Other")


class Severity(models.TextChoices):
    MILD = "mild", _("Mild")
    MODERATE = "moderate", _("Moderate")
    SEVERE = "severe", _("Severe")
    LIFE_THREATENING = "critical", _("Life-threatening")


class DocumentKind(models.TextChoices):
    ID = "id", _("Identity document")
    REPORT = "report", _("Outside report")
    IMAGING = "imaging", _("Imaging")
    CONSENT = "consent", _("Consent form")
    INSURANCE = "insurance", _("Insurance paperwork")
    REFERRAL = "referral", _("Referral letter")
    OTHER = "other", _("Other")


PHONE_VALIDATOR = RegexValidator(
    r"^[0-9+\-\s()]{6,20}$",
    _("Use digits, spaces and + - ( ) only."),
)


class PatientQuerySet(TenantQuerySet):
    def living(self):
        return self.filter(is_deceased=False)

    def active(self):
        return self.alive().filter(is_merged=False)

    def search(self, term):
        """Find by the things a receptionist actually has: a number, a name, a phone."""
        term = (term or "").strip()
        if not term:
            return self.none()
        return self.filter(
            models.Q(mrn__icontains=term)
            | models.Q(full_name__icontains=term)
            | models.Q(phone__icontains=term)
            | models.Q(alt_phone__icontains=term)
            | models.Q(nid_digest=digest(term))
        )


class Patient(SoftDeleteMixin, TenantOwnedModel):
    mrn = models.CharField(
        _("MRN"),
        max_length=30,
        editable=False,
        db_index=True,
        help_text=_("The hospital's registration number for this patient."),
    )
    full_name = models.CharField(_("full name"), max_length=150, validators=[MinLengthValidator(2)])
    gender = models.CharField(_("gender"), max_length=10, choices=Gender.choices)
    date_of_birth = models.DateField(_("date of birth"), null=True, blank=True)
    dob_is_estimated = models.BooleanField(
        _("date of birth is estimated"),
        default=False,
        help_text=_("Set when only an age was given, so the date was worked out from it."),
    )
    blood_group = models.CharField(
        _("blood group"), max_length=8, choices=BloodGroup.choices, default=BloodGroup.UNKNOWN
    )
    marital_status = models.CharField(
        _("marital status"), max_length=10, choices=MaritalStatus.choices, default=MaritalStatus.UNKNOWN
    )

    phone = models.CharField(_("mobile"), max_length=20, blank=True, validators=[PHONE_VALIDATOR])
    alt_phone = models.CharField(_("other phone"), max_length=20, blank=True, validators=[PHONE_VALIDATOR])
    email = models.EmailField(_("email"), blank=True)

    address = models.TextField(_("address"), blank=True)
    city = models.CharField(_("city or upazila"), max_length=80, blank=True)
    district = models.CharField(_("district"), max_length=80, blank=True)
    postcode = models.CharField(_("post code"), max_length=12, blank=True)
    country = models.CharField(_("country"), max_length=60, blank=True, default="Bangladesh")

    nid = EncryptedCharField(_("national ID"), max_length=30, blank=True, digest_field="nid_digest")
    #: A fingerprint of `nid`, which is encrypted: what a search by national ID looks up.
    nid_digest = models.CharField(max_length=64, blank=True, db_index=True, editable=False)
    passport_no = EncryptedCharField(_("passport number"), max_length=30, blank=True)
    birth_certificate_no = models.CharField(_("birth certificate number"), max_length=30, blank=True)

    photo = models.ImageField(
        _("photo"), upload_to=tenant_upload_to("patients"), blank=True, validators=[uploads.check_image]
    )

    guardian_name = models.CharField(_("guardian"), max_length=150, blank=True)
    occupation = models.CharField(_("occupation"), max_length=80, blank=True)
    religion = models.CharField(_("religion"), max_length=40, blank=True)

    branch = models.ForeignKey(
        "masters.Branch",
        on_delete=models.PROTECT,
        related_name="patients",
        verbose_name=_("registered at"),
    )
    registered_on = models.DateField(_("registered on"), default=timezone.localdate)
    registered_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="registered_patients"
    )

    #: Registered in emergency with whatever was known. Cleared by completing the form.
    is_provisional = models.BooleanField(_("details incomplete"), default=False, editable=False)

    is_deceased = models.BooleanField(_("deceased"), default=False)
    died_on = models.DateField(_("date of death"), null=True, blank=True)
    notes = models.TextField(_("notes"), blank=True)

    #: Set when this record lost a merge. It stays readable and redirects to the winner.
    is_merged = models.BooleanField(_("merged away"), default=False, editable=False)
    merged_into = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        related_name="merged_from",
    )

    objects = TenantManager.from_queryset(PatientQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-registered_on", "-id"]
        verbose_name = _("patient")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "mrn"], name="uniq_patient_mrn_per_tenant"),
        ]
        indexes = [
            models.Index(fields=["tenant", "full_name"]),
            models.Index(fields=["tenant", "phone"]),
        ]

    def __str__(self):
        return f"{self.full_name} ({self.mrn})"

    def get_absolute_url(self):
        return reverse("patients:detail", kwargs={"pk": self.pk})

    # ---------------------------------------------------------------------- age

    @staticmethod
    def dob_from_age(years, months=0, today=None):
        """A date of birth that produces this age. Paired with `dob_is_estimated`."""
        today = today or timezone.localdate()
        days = int(round((int(years or 0) + int(months or 0) / 12) * DAYS_IN_YEAR))
        return today - timedelta(days=days)

    @property
    def age_years(self):
        if not self.date_of_birth:
            return None
        end = self.died_on or timezone.localdate()
        years = end.year - self.date_of_birth.year
        if (end.month, end.day) < (self.date_of_birth.month, self.date_of_birth.day):
            years -= 1
        return max(years, 0)

    @property
    def age_display(self):
        """Age the way a clinician writes it: months for babies, years after that."""
        if not self.date_of_birth:
            return "--"
        end = self.died_on or timezone.localdate()
        days = (end - self.date_of_birth).days
        if days < 0:
            return "--"
        if days < 31:
            label = _("%(n)s d") % {"n": days}
        elif days < 365:
            label = _("%(n)s mo") % {"n": days // 30}
        else:
            label = _("%(n)s y") % {"n": self.age_years}
        return f"~{label}" if self.dob_is_estimated else str(label)

    # ------------------------------------------------------------------ summary

    @property
    def critical_allergies(self):
        return [a for a in self.allergies.all() if a.severity in {Severity.SEVERE, Severity.LIFE_THREATENING}]

    @property
    def emergency_contact(self):
        return self.kin.filter(is_emergency_contact=True).first() or self.kin.first()

    def card_payload(self):
        """What the QR on the patient card encodes: enough to find the record, no more.

        Deliberately not a name or a phone number. Patient cards get photographed,
        left on desks and posted in group chats, and a QR that reads out personal
        details to anyone who scans it is a leak waiting to happen.
        """
        return f"{self.tenant.slug}:{self.mrn}"


class NextOfKin(TenantOwnedModel):
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="kin")
    name = models.CharField(_("name"), max_length=150)
    relationship = models.CharField(_("relationship"), max_length=60)
    phone = models.CharField(_("phone"), max_length=20, blank=True, validators=[PHONE_VALIDATOR])
    address = models.TextField(_("address"), blank=True)
    is_emergency_contact = models.BooleanField(_("call first in an emergency"), default=True)

    class Meta:
        ordering = ["-is_emergency_contact", "name"]
        verbose_name = _("next of kin")
        verbose_name_plural = _("next of kin")

    def __str__(self):
        return f"{self.name} ({self.relationship})"


class PatientAllergy(TenantOwnedModel):
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="allergies")
    substance = models.CharField(_("allergic to"), max_length=120)
    kind = models.CharField(_("kind"), max_length=12, choices=AllergyKind.choices, default=AllergyKind.DRUG)
    severity = models.CharField(
        _("severity"), max_length=10, choices=Severity.choices, default=Severity.MODERATE
    )
    reaction = models.CharField(_("reaction"), max_length=200, blank=True)
    noted_on = models.DateField(_("noted on"), default=timezone.localdate)
    noted_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["-severity", "substance"]
        verbose_name = _("allergy")
        verbose_name_plural = _("allergies")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "patient", "substance"], name="uniq_allergy_per_patient"
            ),
        ]

    def __str__(self):
        return self.substance

    @property
    def is_critical(self):
        return self.severity in {Severity.SEVERE, Severity.LIFE_THREATENING}


class ChronicCondition(TenantOwnedModel):
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="conditions")
    name = models.CharField(_("condition"), max_length=150)
    diagnosis = models.ForeignKey(
        "masters.Diagnosis",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("ICD-10"),
    )
    since = models.DateField(_("since"), null=True, blank=True)
    notes = models.CharField(_("notes"), max_length=250, blank=True)
    is_active = models.BooleanField(_("ongoing"), default=True)

    class Meta:
        ordering = ["-is_active", "name"]
        verbose_name = _("long-term condition")

    def __str__(self):
        return self.name


class PatientInsurance(TenantOwnedModel):
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="policies")
    #: The company on our own list, which is what a claim is sent to. `provider` is
    #: whatever is printed on the card, and may be all that is known at registration.
    payer = models.ForeignKey(
        "masters.Payer",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="policies",
        verbose_name=_("who pays us"),
        help_text=_("Needed before anything can be claimed."),
    )
    provider = models.CharField(_("insurer or company"), max_length=150)
    policy_no = models.CharField(_("policy number"), max_length=60)
    holder_name = models.CharField(_("policy holder"), max_length=150, blank=True)
    valid_from = models.DateField(_("valid from"), null=True, blank=True)
    valid_to = models.DateField(_("valid to"), null=True, blank=True)
    coverage_limit = models.DecimalField(
        _("cover limit"), max_digits=12, decimal_places=2, null=True, blank=True
    )
    copay_percent = models.DecimalField(_("patient pays (%)"), max_digits=5, decimal_places=2, default=0)
    is_primary = models.BooleanField(_("primary cover"), default=True)
    note = models.CharField(_("note"), max_length=200, blank=True)

    class Meta:
        ordering = ["-is_primary", "provider"]
        verbose_name = _("insurance policy")
        verbose_name_plural = _("insurance policies")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "patient", "provider", "policy_no"], name="uniq_policy_per_patient"
            ),
        ]

    def __str__(self):
        return f"{self.provider} {self.policy_no}"

    @property
    def is_in_force(self):
        return self.in_force_on(timezone.localdate())

    def in_force_on(self, day):
        if self.valid_from and self.valid_from > day:
            return False
        return not (self.valid_to and self.valid_to < day)


class PatientDocument(TenantOwnedModel):
    """The document vault: scans and reports that arrived on paper."""

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="documents")
    title = models.CharField(_("title"), max_length=150)
    kind = models.CharField(
        _("kind"), max_length=12, choices=DocumentKind.choices, default=DocumentKind.OTHER
    )
    file = models.FileField(
        _("file"), upload_to=tenant_upload_to("patient-docs"), validators=[uploads.check_document]
    )
    note = models.CharField(_("note"), max_length=250, blank=True)
    document_date = models.DateField(_("dated"), null=True, blank=True)
    uploaded_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("patient document")

    def __str__(self):
        return self.title

    @property
    def extension(self):
        name = (self.file.name or "").rsplit(".", 1)
        return name[-1].lower() if len(name) == 2 else ""


class PatientMerge(TenantOwnedModel):
    """A record of two records becoming one.

    Kept because a merge is destructive in effect even though nothing is deleted: a
    year later somebody will ask why two MRNs became one, and "the system did it" is
    not an answer a hospital can give an auditor.
    """

    kept = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="merges_won")
    merged = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="merges_lost")
    merged_mrn = models.CharField(_("MRN that was merged away"), max_length=30)
    reason = models.CharField(_("reason"), max_length=250, blank=True)
    moved = models.JSONField(_("what moved"), default=dict, blank=True)
    left_behind = models.JSONField(
        _("what stayed put"),
        default=dict,
        blank=True,
        help_text=_("Rows the surviving record already had, so they were not moved across."),
    )
    performed_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("patient merge")

    def __str__(self):
        return f"{self.merged_mrn} -> {self.kept.mrn}"
