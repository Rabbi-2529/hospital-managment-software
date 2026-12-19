"""The people who work here: who they are, when they came, and what they are paid.

An `Employee` is not an `accounts.User`. A cleaner has a salary and no sign-in, and a
visiting consultant has a sign-in and no salary. Where somebody has both, the two are
joined, and the duty roster (which is kept against the sign-in) counts for attendance.

* `people.py`: joining, leaving and everything about leave.
* `timekeeping.py`: clock times in, and one state for every day out.
* `payroll.py`: the monthly run, built from the two above.
"""

from datetime import timedelta
from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q, Sum
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core import uploads
from apps.core.choices import Gender
from apps.core.crypto import EncryptedCharField
from apps.core.models import TenantManager, TenantOwnedModel, TenantQuerySet
from apps.core.numbered import (
    ActiveQuerySet,
    NumberedModel,
    amount_field,
    money,
    unique_number,
    user_key,
)
from apps.core.storage import tenant_upload_to
from apps.patients.models import BloodGroup

#: Warn this long before a contract or a licence runs out.
ENDING_DAYS = 45


def _days_field(label, **kwargs):
    return models.DecimalField(label, max_digits=5, decimal_places=1, **kwargs)


# --------------------------------------------------------------------- employees


class EmploymentKind(models.TextChoices):
    PERMANENT = "permanent", _("Permanent")
    PROBATION = "probation", _("On probation")
    CONTRACT = "contract", _("On contract")
    PART_TIME = "part_time", _("Part time")
    INTERN = "intern", _("Intern")
    LOCUM = "locum", _("Locum")


class ExitKind(models.TextChoices):
    RESIGNED = "resigned", _("Resigned")
    RETIRED = "retired", _("Retired")
    ENDED = "ended", _("Contract ended")
    DISMISSED = "dismissed", _("Dismissed")
    DIED = "died", _("Died")


class Weekday(models.IntegerChoices):
    MONDAY = 0, _("Monday")
    TUESDAY = 1, _("Tuesday")
    WEDNESDAY = 2, _("Wednesday")
    THURSDAY = 3, _("Thursday")
    FRIDAY = 4, _("Friday")
    SATURDAY = 5, _("Saturday")
    SUNDAY = 6, _("Sunday")


class EmployeeQuerySet(TenantQuerySet):
    def here(self, on=None):
        """Working here on a day."""
        on = on or timezone.localdate()
        return self.between(on, on)

    def between(self, start, end):
        """Working here on at least one of those days."""
        return self.filter(joined_on__lte=end).filter(Q(left_on__isnull=True) | Q(left_on__gte=start))

    def search(self, term):
        term = (term or "").strip()
        if not term:
            return self.none()
        return self.filter(
            Q(number__icontains=term) | Q(full_name__icontains=term) | Q(phone__icontains=term)
        )


class Employee(NumberedModel):
    user = models.OneToOneField(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="employee",
        verbose_name=_("sign-in"),
        help_text=_("If they use this system. It joins their rota and lets them see their own payslips."),
    )
    full_name = models.CharField(_("full name"), max_length=150)
    gender = models.CharField(_("gender"), max_length=10, choices=Gender.choices)
    date_of_birth = models.DateField(_("date of birth"), null=True, blank=True)
    phone = models.CharField(_("phone"), max_length=30)
    email = models.EmailField(_("email"), blank=True)
    nid = EncryptedCharField(_("national ID"), max_length=30, blank=True)
    blood_group = models.CharField(
        _("blood group"), max_length=8, choices=BloodGroup.choices, default=BloodGroup.UNKNOWN
    )
    address = models.CharField(_("present address"), max_length=250, blank=True)
    home_address = models.CharField(_("permanent address"), max_length=250, blank=True)
    emergency_name = models.CharField(_("who to call in an emergency"), max_length=150, blank=True)
    emergency_phone = models.CharField(_("their phone"), max_length=30, blank=True)

    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="employees")
    department = models.ForeignKey(
        "masters.Department", on_delete=models.PROTECT, null=True, blank=True, related_name="employees"
    )
    designation = models.ForeignKey(
        "masters.Designation", on_delete=models.PROTECT, null=True, blank=True, related_name="employees"
    )
    manager = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="team",
        verbose_name=_("reports to"),
        help_text=_("Can approve their leave."),
    )
    kind = models.CharField(
        _("employed as"), max_length=10, choices=EmploymentKind.choices, default=EmploymentKind.PERMANENT
    )
    joined_on = models.DateField(_("joined"), default=timezone.localdate)
    confirmed_on = models.DateField(_("confirmed"), null=True, blank=True)

    shift = models.ForeignKey(
        "masters.Shift",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("usual shift"),
    )
    follows_roster = models.BooleanField(
        _("works to the duty roster"),
        default=False,
        help_text=_("Only the days on the roster count as working days. For nurses and doctors on shifts."),
    )
    weekly_off = models.PositiveSmallIntegerField(
        _("day off each week"), choices=Weekday.choices, null=True, blank=True, default=Weekday.FRIDAY
    )
    device_id = models.CharField(
        _("number on the attendance machine"),
        max_length=30,
        blank=True,
        help_text=_("If it is not the same."),
    )

    mode = models.ForeignKey(
        "masters.PaymentMode",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("paid by"),
    )
    bank_name = models.CharField(_("bank and branch"), max_length=120, blank=True)
    bank_account = EncryptedCharField(_("account number"), max_length=40, blank=True)

    left_on = models.DateField(_("last day"), null=True, blank=True)
    exit_kind = models.CharField(_("how they left"), max_length=10, choices=ExitKind.choices, blank=True)
    exit_note = models.CharField(_("note"), max_length=250, blank=True)
    exited_by = user_key()

    objects = TenantManager.from_queryset(EmployeeQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["full_name"]
        verbose_name = _("employee")
        constraints = [
            unique_number("employee"),
            models.UniqueConstraint(
                fields=["tenant", "device_id"],
                condition=Q(device_id__gt=""),
                name="uniq_employee_device_per_tenant",
            ),
        ]
        indexes = [models.Index(fields=["tenant", "left_on"])]
        permissions = [
            ("exit_employee", "Can record that somebody has left"),
            ("report_employee", "Can see HR reports"),
        ]

    def __str__(self):
        return f"{self.full_name} ({self.number})"

    def get_absolute_url(self):
        return reverse("hrm:employee", args=[self.pk])

    def works_on(self, day):
        return self.joined_on <= day and (self.left_on is None or self.left_on >= day)

    def salary_on(self, day):
        return self.salaries.filter(starts_on__lte=day).order_by("-starts_on").first()

    @property
    def status(self):
        today = timezone.localdate()
        if self.left_on and self.left_on < today:
            return "left"
        if self.left_on:
            return "leaving"
        return "here" if self.joined_on <= today else "joining"

    def get_status_display(self):
        return {
            "left": _("Left"),
            "leaving": _("Leaving"),
            "joining": _("Not started yet"),
            "here": _("Working here"),
        }[self.status]

    @property
    def status_class(self):
        return {"left": "badge-muted", "leaving": "badge-warning", "joining": "badge-info"}.get(
            self.status, "badge-success"
        )


class EndingQuerySet(TenantQuerySet):
    def _for_people_here(self):
        return self.filter(
            Q(employee__left_on__isnull=True) | Q(employee__left_on__gte=timezone.localdate())
        ).select_related("employee")


class ContractQuerySet(EndingQuerySet):
    def ending(self):
        soon = timezone.localdate() + timedelta(days=ENDING_DAYS)
        later = Contract.objects.filter(
            employee=models.OuterRef("employee"), starts_on__gt=models.OuterRef("ends_on")
        )
        return self._for_people_here().filter(ends_on__lte=soon).exclude(models.Exists(later))


class Contract(TenantOwnedModel):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="contracts")
    kind = models.CharField(_("kind"), max_length=10, choices=EmploymentKind.choices)
    starts_on = models.DateField(_("from"))
    ends_on = models.DateField(_("until"), null=True, blank=True, help_text=_("Blank if it has no end."))
    terms = models.TextField(_("terms"), blank=True)
    file = models.FileField(
        _("signed copy"), upload_to=tenant_upload_to("staff"), blank=True, validators=[uploads.check_document]
    )
    added_by = user_key()

    objects = TenantManager.from_queryset(ContractQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-starts_on", "-pk"]
        verbose_name = _("employment contract")

    def __str__(self):
        return f"{self.employee}: {self.get_kind_display()}"


class StaffDocumentKind(models.TextChoices):
    IDENTITY = "identity", _("Identity")
    CERTIFICATE = "certificate", _("Certificate")
    LICENCE = "licence", _("Licence or registration")
    LETTER = "letter", _("Letter")
    OTHER = "other", _("Other")


class StaffDocumentQuerySet(EndingQuerySet):
    def ending(self):
        soon = timezone.localdate() + timedelta(days=ENDING_DAYS)
        return self._for_people_here().filter(expires_on__lte=soon)


class StaffDocument(TenantOwnedModel):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="documents")
    title = models.CharField(_("title"), max_length=120)
    kind = models.CharField(
        _("kind"), max_length=12, choices=StaffDocumentKind.choices, default=StaffDocumentKind.OTHER
    )
    file = models.FileField(
        _("file"), upload_to=tenant_upload_to("staff"), validators=[uploads.check_document]
    )
    expires_on = models.DateField(_("valid until"), null=True, blank=True)
    added_by = user_key()

    objects = TenantManager.from_queryset(StaffDocumentQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("staff document")

    def __str__(self):
        return self.title


# -------------------------------------------------------------------- attendance


class Punch(TenantOwnedModel):
    """One clock time, exactly as the machine gave it. Never changed, so never argued with."""

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="punches")
    at = models.DateTimeField(_("at"))

    class Meta:
        ordering = ["at"]
        verbose_name = _("clock time")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "employee", "at"], name="uniq_punch_per_moment"),
        ]

    def __str__(self):
        return f"{self.employee} {timezone.localtime(self.at):%d %b %Y %H:%M}"


class DayState(models.TextChoices):
    PRESENT = "present", _("Present")
    HALF = "half", _("Half day")
    ABSENT = "absent", _("Absent")


class Attendance(TenantOwnedModel):
    """One person, one day. No row means nobody has said anything about it yet."""

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="attendance")
    on_date = models.DateField(_("date"))
    shift = models.ForeignKey(
        "masters.Shift", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    state = models.CharField(_("state"), max_length=8, choices=DayState.choices, default=DayState.PRESENT)
    came_at = models.DateTimeField(_("came"), null=True, blank=True)
    left_at = models.DateTimeField(_("left"), null=True, blank=True)
    late_minutes = models.PositiveSmallIntegerField(_("late (minutes)"), default=0)
    extra_minutes = models.PositiveSmallIntegerField(_("after hours (minutes)"), default=0)
    #: What somebody agreed to pay for. Null until they have looked at it.
    overtime_minutes = models.PositiveSmallIntegerField(_("overtime (minutes)"), null=True, blank=True)
    overtime_by = user_key()
    #: Entered or corrected by a person. The machine does not write over it.
    by_hand = models.BooleanField(_("by hand"), default=False)
    note = models.CharField(_("note"), max_length=200, blank=True)
    marked_by = user_key()

    class Meta:
        ordering = ["-on_date", "employee__full_name"]
        verbose_name = _("attendance")
        verbose_name_plural = _("attendance")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "employee", "on_date"], name="uniq_attendance_per_day"),
        ]
        indexes = [models.Index(fields=["tenant", "on_date"])]
        permissions = [("approve_attendance", "Can approve overtime")]

    def __str__(self):
        return f"{self.employee} {self.on_date}"

    @property
    def extra_hours(self):
        return (Decimal(self.extra_minutes) / 60).quantize(Decimal("0.1"))


# ------------------------------------------------------------------------- leave


class LeaveType(TenantOwnedModel):
    name = models.CharField(_("name"), max_length=60)
    code = models.CharField(_("code"), max_length=10)
    days_per_year = _days_field(_("days a year"), default=0, validators=[MinValueValidator(0)])
    is_paid = models.BooleanField(_("paid"), default=True)
    carry_up_to = _days_field(
        _("days that can be carried over"), default=0, validators=[MinValueValidator(0)]
    )
    counts_days_off = models.BooleanField(
        _("counts days off and holidays"),
        default=False,
        help_text=_("For maternity leave and the like, where every day on the calendar counts."),
    )
    for_gender = models.CharField(_("only for"), max_length=10, choices=Gender.choices, blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("leave type")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_leavetype_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class LeaveStatus(models.TextChoices):
    ASKED = "asked", _("Waiting")
    APPROVED = "approved", _("Approved")
    REFUSED = "refused", _("Refused")
    CANCELLED = "cancelled", _("Cancelled")


class LeaveApplicationQuerySet(TenantQuerySet):
    def waiting(self):
        return self.filter(status=LeaveStatus.ASKED)

    def approved(self):
        return self.filter(status=LeaveStatus.APPROVED)

    def standing(self):
        return self.filter(status__in=[LeaveStatus.ASKED, LeaveStatus.APPROVED])

    def touching(self, start, end):
        return self.filter(from_date__lte=end, to_date__gte=start)


class LeaveApplication(TenantOwnedModel):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="leave")
    leave_type = models.ForeignKey(LeaveType, on_delete=models.PROTECT, related_name="applications")
    from_date = models.DateField(_("from"))
    to_date = models.DateField(_("to"))
    is_half_day = models.BooleanField(_("half a day"), default=False)
    #: Working days it uses up, counted when it was asked for.
    days = _days_field(_("days"))
    reason = models.CharField(_("why"), max_length=250)
    status = models.CharField(
        _("status"), max_length=10, choices=LeaveStatus.choices, default=LeaveStatus.ASKED
    )
    asked_at = models.DateTimeField(_("asked"), default=timezone.now)
    asked_by = user_key()
    decided_at = models.DateTimeField(_("decided"), null=True, blank=True)
    decided_by = user_key()
    decision_note = models.CharField(_("note"), max_length=200, blank=True)
    #: For a doctor, the same days closed in the appointment book.
    clinic_leave = models.OneToOneField(
        "staff.Leave", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    objects = TenantManager.from_queryset(LeaveApplicationQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-from_date", "-pk"]
        verbose_name = _("leave application")
        indexes = [models.Index(fields=["tenant", "status", "from_date"])]
        permissions = [("approve_leaveapplication", "Can approve anybody's leave")]

    def __str__(self):
        return f"{self.employee.full_name}: {self.leave_type}, {self.from_date:%d %b %Y}"

    def get_absolute_url(self):
        return reverse("hrm:leave", args=[self.pk])

    @property
    def status_class(self):
        return {
            LeaveStatus.ASKED: "badge-warning",
            LeaveStatus.APPROVED: "badge-success",
            LeaveStatus.REFUSED: "badge-danger",
        }.get(self.status, "badge-muted")


class LeaveAdjustment(TenantOwnedModel):
    """Days given or taken by hand, and the ones brought over from last year."""

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="leave_adjustments")
    leave_type = models.ForeignKey(LeaveType, on_delete=models.PROTECT, related_name="adjustments")
    year = models.PositiveSmallIntegerField(
        _("year"), validators=[MinValueValidator(2000), MaxValueValidator(2100)]
    )
    days = _days_field(_("days"), help_text=_("Below nought takes days away."))
    reason = models.CharField(_("why"), max_length=200)
    is_carried = models.BooleanField(default=False, editable=False)
    added_by = user_key()

    class Meta:
        ordering = ["-year", "-pk"]
        verbose_name = _("leave adjustment")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "employee", "leave_type", "year"],
                condition=Q(is_carried=True),
                name="uniq_leave_carried_per_year",
            ),
        ]

    def __str__(self):
        return f"{self.employee}: {self.leave_type} {self.year}, {self.days}"


# ----------------------------------------------------------------------- salaries


class PayKind(models.TextChoices):
    EARNING = "earning", _("Added")
    DEDUCTION = "deduction", _("Taken off")


class PayItem(TenantOwnedModel):
    """House rent, medical allowance, provident fund: a line on a payslip."""

    name = models.CharField(_("name"), max_length=80)
    code = models.CharField(_("code"), max_length=15)
    kind = models.CharField(_("kind"), max_length=10, choices=PayKind.choices, default=PayKind.EARNING)
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-kind", "name"]
        verbose_name = _("pay item")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_payitem_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class SalaryStructure(TenantOwnedModel):
    """What comes on top of the basic, and off it, for everybody on one kind of pay."""

    name = models.CharField(_("name"), max_length=80)
    code = models.CharField(_("code"), max_length=15)
    pays_overtime = models.BooleanField(_("pays overtime"), default=True)
    overtime_times = models.DecimalField(
        _("overtime is paid at"),
        max_digits=4,
        decimal_places=2,
        default=2,
        validators=[MinValueValidator(0)],
        help_text=_("Times the ordinary hour. The Labour Act says twice."),
    )
    hours_per_month = models.PositiveSmallIntegerField(
        _("ordinary hours in a month"),
        default=208,
        validators=[MinValueValidator(1), MaxValueValidator(744)],
        help_text=_("What the basic is divided by to find the ordinary hour."),
    )
    is_active = models.BooleanField(_("active"), default=True)

    objects = TenantManager.from_queryset(ActiveQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["name"]
        verbose_name = _("salary structure")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_salarystructure_code_per_tenant"),
        ]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("hrm:structure", args=[self.pk])


class HowMuch(models.TextChoices):
    PERCENT = "percent", _("% of the basic")
    AMOUNT = "amount", _("a fixed amount")


class StructureLine(TenantOwnedModel):
    structure = models.ForeignKey(SalaryStructure, on_delete=models.CASCADE, related_name="lines")
    item = models.ForeignKey(PayItem, on_delete=models.PROTECT, related_name="+")
    value = amount_field(_("how much"))
    how = models.CharField(_("of what"), max_length=8, choices=HowMuch.choices, default=HowMuch.PERCENT)

    class Meta:
        ordering = ["-item__kind", "pk"]
        verbose_name = _("salary structure line")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "structure", "item"], name="uniq_structure_line_per_item"
            ),
        ]

    def __str__(self):
        return f"{self.structure}: {self.item}"

    def amount_for(self, basic):
        return money(basic * self.value / 100 if self.how == HowMuch.PERCENT else self.value)


class SalaryReason(models.TextChoices):
    START = "start", _("Starting pay")
    INCREMENT = "increment", _("Increment")
    PROMOTION = "promotion", _("Promotion")
    CORRECTION = "correction", _("Correction")


class Salary(TenantOwnedModel):
    """What somebody is paid from a day on. A raise is another row, so the old one stays."""

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="salaries")
    structure = models.ForeignKey(SalaryStructure, on_delete=models.PROTECT, related_name="salaries")
    basic = amount_field(_("basic"))
    starts_on = models.DateField(_("from"))
    reason = models.CharField(
        _("why"), max_length=10, choices=SalaryReason.choices, default=SalaryReason.START
    )
    note = models.CharField(_("note"), max_length=200, blank=True)
    set_by = user_key()

    class Meta:
        ordering = ["-starts_on"]
        verbose_name = _("salary")
        verbose_name_plural = _("salaries")
        constraints = [
            models.UniqueConstraint(fields=["tenant", "employee", "starts_on"], name="uniq_salary_per_day"),
        ]

    def __str__(self):
        return f"{self.employee}: {self.basic}"

    def parts(self, kind):
        """[(pay item, amount)] of one kind, for a whole month."""
        return [
            (line.item, line.amount_for(self.basic))
            for line in self.structure.lines.all()
            if line.item.kind == kind
        ]

    @property
    def gross(self):
        return money(self.basic + sum(amount for _item, amount in self.parts(PayKind.EARNING)))


# ------------------------------------------------------------------------- loans


class LoanKind(models.TextChoices):
    LOAN = "loan", _("Loan")
    ADVANCE = "advance", _("Advance on salary")


class LoanStatus(models.TextChoices):
    ASKED = "asked", _("Waiting for approval")
    APPROVED = "approved", _("Approved, to be paid out")
    GIVEN = "given", _("Being paid back")
    SETTLED = "settled", _("Paid back")
    REFUSED = "refused", _("Refused")


class LoanQuerySet(TenantQuerySet):
    def owing(self):
        return self.filter(status=LoanStatus.GIVEN)


class Loan(NumberedModel):
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="loans")
    kind = models.CharField(_("kind"), max_length=8, choices=LoanKind.choices, default=LoanKind.ADVANCE)
    amount = amount_field(_("amount"))
    instalment = amount_field(_("taken off each month"))
    first_month = models.DateField(_("starting with"), help_text=_("Any day in that month."))
    reason = models.CharField(_("why"), max_length=200)
    status = models.CharField(
        _("status"), max_length=10, choices=LoanStatus.choices, default=LoanStatus.ASKED
    )
    asked_by = user_key()
    asked_at = models.DateTimeField(_("asked"), default=timezone.now)
    decided_by = user_key()
    decided_at = models.DateTimeField(_("decided"), null=True, blank=True)
    decision_note = models.CharField(_("note"), max_length=200, blank=True)
    given_on = models.DateField(_("paid out"), null=True, blank=True)
    given_by = user_key()
    mode = models.ForeignKey(
        "masters.PaymentMode", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    reference = models.CharField(_("cheque or transaction number"), max_length=60, blank=True)

    objects = TenantManager.from_queryset(LoanQuerySet)()  # noqa: DJ012

    class Meta:
        ordering = ["-asked_at", "-pk"]
        verbose_name = _("staff loan")
        constraints = [unique_number("staffloan")]
        permissions = [("approve_loan", "Can approve staff loans"), ("pay_loan", "Can pay out staff loans")]

    def get_absolute_url(self):
        return reverse("hrm:loan", args=[self.pk])

    @property
    def repaid(self):
        return money(self.repayments.aggregate(n=Sum("amount"))["n"])

    @property
    def left(self):
        return self.amount - self.repaid

    @property
    def status_class(self):
        return {
            LoanStatus.ASKED: "badge-warning",
            LoanStatus.APPROVED: "badge-info",
            LoanStatus.GIVEN: "badge-info",
            LoanStatus.SETTLED: "badge-success",
        }.get(self.status, "badge-muted")


# ----------------------------------------------------------------------- payroll


class RunStatus(models.TextChoices):
    DRAFT = "draft", _("Being made up")
    APPROVED = "approved", _("Approved, to be paid")
    PAID = "paid", _("Paid")


class PayrollRun(NumberedModel):
    """One branch, one month."""

    branch = models.ForeignKey("masters.Branch", on_delete=models.PROTECT, related_name="+")
    month = models.DateField(_("month"), help_text=_("The first of it."))
    status = models.CharField(_("status"), max_length=10, choices=RunStatus.choices, default=RunStatus.DRAFT)
    made_by = user_key()
    worked_out_at = models.DateTimeField(_("worked out"), null=True, blank=True)
    approved_by = user_key()
    approved_at = models.DateTimeField(_("approved"), null=True, blank=True)

    class Meta:
        ordering = ["-month", "branch__name"]
        verbose_name = _("payroll run")
        constraints = [
            unique_number("payrollrun"),
            models.UniqueConstraint(fields=["tenant", "branch", "month"], name="uniq_payrollrun_per_month"),
        ]
        permissions = [
            ("approve_payrollrun", "Can approve the payroll"),
            ("pay_payrollrun", "Can record salaries as paid"),
        ]

    def __str__(self):
        return f"{self.month:%B %Y}, {self.branch}"

    def get_absolute_url(self):
        return reverse("hrm:run", args=[self.pk])

    @property
    def status_class(self):
        return {RunStatus.DRAFT: "badge-warning", RunStatus.APPROVED: "badge-info"}.get(
            self.status, "badge-success"
        )


class Payslip(NumberedModel):
    run = models.ForeignKey(PayrollRun, on_delete=models.CASCADE, related_name="slips")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="payslips")
    #: As they were that month. A later promotion does not rewrite an old payslip.
    designation = models.CharField(_("designation"), max_length=120, blank=True)
    department = models.CharField(_("department"), max_length=120, blank=True)
    bank_name = models.CharField(_("bank and branch"), max_length=120, blank=True)
    bank_account = EncryptedCharField(_("account number"), max_length=40, blank=True)

    days_in_month = models.PositiveSmallIntegerField(_("days in the month"))
    days_employed = models.PositiveSmallIntegerField(_("days employed"))
    days_unpaid = _days_field(_("days without pay"), default=0)
    overtime_minutes = models.PositiveIntegerField(_("overtime (minutes)"), default=0)
    earned = amount_field(_("earned"))
    taken_off = amount_field(_("taken off"))
    net = models.DecimalField(_("to be paid"), max_digits=14, decimal_places=2, default=0)

    mode = models.ForeignKey(
        "masters.PaymentMode", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    reference = models.CharField(_("cheque or transaction number"), max_length=60, blank=True)
    paid_on = models.DateField(_("paid on"), null=True, blank=True)
    paid_by = user_key()

    class Meta:
        ordering = ["employee__full_name"]
        verbose_name = _("payslip")
        constraints = [
            unique_number("payslip"),
            models.UniqueConstraint(fields=["tenant", "run", "employee"], name="uniq_payslip_per_run"),
        ]

    def __str__(self):
        return f"{self.employee.full_name}, {self.run.month:%B %Y}"

    def get_absolute_url(self):
        return reverse("hrm:slip", args=[self.pk])

    @property
    def overtime_hours(self):
        return (Decimal(self.overtime_minutes) / 60).quantize(Decimal("0.1"))


class LineSource(models.TextChoices):
    SALARY = "salary", _("Salary")
    UNPAID = "unpaid", _("Days without pay")
    OVERTIME = "overtime", _("Overtime")
    LOAN = "loan", _("Loan")
    HAND = "hand", _("By hand")


class PayslipLine(TenantOwnedModel):
    payslip = models.ForeignKey(Payslip, on_delete=models.CASCADE, related_name="lines")
    label = models.CharField(_("what"), max_length=120)
    kind = models.CharField(_("kind"), max_length=10, choices=PayKind.choices)
    amount = amount_field(_("amount"))
    source = models.CharField(_("from"), max_length=10, choices=LineSource.choices, default=LineSource.HAND)
    loan = models.ForeignKey(Loan, on_delete=models.PROTECT, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["-kind", "pk"]
        verbose_name = _("payslip line")

    def __str__(self):
        return f"{self.label}: {self.amount}"


class LoanRepayment(TenantOwnedModel):
    loan = models.ForeignKey(Loan, on_delete=models.CASCADE, related_name="repayments")
    payslip = models.ForeignKey(
        Payslip, on_delete=models.CASCADE, null=True, blank=True, related_name="repayments"
    )
    amount = amount_field(_("amount"))
    paid_on = models.DateField(_("date"), default=timezone.localdate)
    note = models.CharField(_("note"), max_length=200, blank=True)
    added_by = user_key()

    class Meta:
        ordering = ["paid_on", "pk"]
        verbose_name = _("loan repayment")

    def __str__(self):
        return f"{self.loan}: {self.amount}"
