"""What is said about each thing. Written out field by field: a column added to a model later
does not appear here until somebody decides that it should.

A link to another record is its number, with its name beside it where a list would otherwise
take one call a row to read.
"""

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.appointments.models import Appointment
from apps.billing.models import Bill, BillLine, Receipt, ReceiptPart
from apps.emr.models import Consultation, ConsultationDiagnosis, Prescription, PrescriptionItem, Vitals
from apps.inventory.models import Item, ItemLevel
from apps.ipd.models import Admission
from apps.lab.models import LabOrder, LabOrderItem, LabResult, LabTest
from apps.masters.models import Branch, Department, Medicine, Service
from apps.patients.models import ChronicCondition, Patient, PatientAllergy
from apps.pharmacy.models import StockLevel
from apps.staff.models import Doctor


@extend_schema_field(OpenApiTypes.INT)
class Mine(serializers.PrimaryKeyRelatedField):
    """A link to a record of the caller's own hospital.

    The rows are found when they are asked for. Given as a queryset they would be found when
    this file is read, with no hospital to find them for, and stay empty for good.
    """

    def __init__(self, find, **kwargs):
        self.find = find
        super().__init__(**kwargs)

    def get_queryset(self):
        return self.find()


def name_of(path, **kwargs):
    return serializers.CharField(source=path, read_only=True, default=None, **kwargs)


# ---------------------------------------------------------------------- signing in


class SignInSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(trim_whitespace=False, write_only=True, max_length=200)
    device = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=200,
        help_text="A name for the app, shown to the hospital.",
    )


class RefreshSerializer(serializers.Serializer):
    refresh = serializers.CharField(max_length=200)


class PairSerializer(serializers.Serializer):
    access = serializers.CharField(help_text="Send this as `Authorization: Bearer`.")
    expires_in = serializers.IntegerField(help_text="Seconds until the access token stops working.")
    refresh = serializers.CharField(help_text="Good for one use. Each use gives a new one.")


class WhoSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=["key", "user"])
    name = serializers.CharField()
    email = serializers.EmailField(allow_null=True)
    hospital = serializers.CharField()
    hospital_slug = serializers.CharField()
    read_only = serializers.BooleanField(help_text="True once the hospital's subscription has run out.")
    scopes = serializers.ListField(child=serializers.CharField())


# ------------------------------------------------------------------------ directory


class BranchSerializer(serializers.ModelSerializer):
    class Meta:
        model = Branch
        fields = ["id", "name", "code", "is_main", "phone", "email", "address", "city", "district"]


class DepartmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Department
        fields = ["id", "name", "code", "kind", "branch", "phone_extension"]


class ServiceSerializer(serializers.ModelSerializer):
    category_name = name_of("category.name")

    class Meta:
        model = Service
        fields = ["id", "name", "code", "category", "category_name", "department", "base_price", "is_taxable"]


class DoctorSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source="display_name", read_only=True)
    department_name = name_of("department.name")
    designation_name = name_of("designation.name")

    class Meta:
        model = Doctor
        fields = [
            "id",
            "name",
            "code",
            "registration_no",
            "department",
            "department_name",
            "designation_name",
            "qualifications",
            "experience_years",
            "consultation_fee",
            "followup_fee",
            "takes_appointments",
            "bio",
            "updated_at",
        ]


class SlotSerializer(serializers.Serializer):
    start = serializers.DateTimeField(help_text="Send this back as `start_at` to book it.")
    end = serializers.DateTimeField()
    free = serializers.IntegerField(help_text="How many more can be booked at this time.")
    is_open = serializers.BooleanField()


# ------------------------------------------------------------------------- patients


class PatientSerializer(serializers.ModelSerializer):
    branch = Mine(
        lambda: Branch.objects.usable(), required=False, help_text="Left out, it is the main branch."
    )
    age = serializers.IntegerField(source="age_years", read_only=True, allow_null=True)
    confirm_duplicate = serializers.BooleanField(
        write_only=True,
        required=False,
        default=False,
        help_text="Register them although somebody like them is there already.",
    )

    class Meta:
        model = Patient
        fields = [
            "id",
            "mrn",
            "full_name",
            "gender",
            "date_of_birth",
            "dob_is_estimated",
            "age",
            "blood_group",
            "marital_status",
            "phone",
            "alt_phone",
            "email",
            "address",
            "city",
            "district",
            "postcode",
            "country",
            "nid",
            "passport_no",
            "birth_certificate_no",
            "guardian_name",
            "occupation",
            "religion",
            "branch",
            "registered_on",
            "is_provisional",
            "is_deceased",
            "died_on",
            "merged_into",
            "confirm_duplicate",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "mrn",
            "registered_on",
            "is_provisional",
            "is_deceased",
            "died_on",
            "merged_into",
            "created_at",
            "updated_at",
        ]
        extra_kwargs = {"date_of_birth": {"required": True, "allow_null": False}}

    def validate_date_of_birth(self, day):
        if day > timezone.localdate():
            raise serializers.ValidationError(_("That is in the future."))
        return day


class AllergySerializer(serializers.ModelSerializer):
    class Meta:
        model = PatientAllergy
        fields = ["id", "substance", "kind", "severity", "reaction", "noted_on"]


class ConditionSerializer(serializers.ModelSerializer):
    icd10 = name_of("diagnosis.code", allow_null=True)

    class Meta:
        model = ChronicCondition
        fields = ["id", "name", "icd10", "since", "notes", "is_active"]


# --------------------------------------------------------------------- appointments


class AppointmentSerializer(serializers.ModelSerializer):
    patient_name = name_of("patient.full_name")
    patient_mrn = name_of("patient.mrn")
    doctor_name = name_of("doctor.display_name")
    branch_name = name_of("branch.name")

    class Meta:
        model = Appointment
        fields = [
            "id",
            "patient",
            "patient_name",
            "patient_mrn",
            "doctor",
            "doctor_name",
            "branch",
            "branch_name",
            "department",
            "start_at",
            "end_at",
            "status",
            "source",
            "visit_kind",
            "reason",
            "fee",
            "token_no",
            "checked_in_at",
            "completed_at",
            "cancelled_at",
            "cancel_reason",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class BookingSerializer(serializers.Serializer):
    patient = Mine(lambda: Patient.objects.active().living())
    doctor = Mine(lambda: Doctor.objects.bookable())
    branch = Mine(
        lambda: Branch.objects.usable(), required=False, help_text="Left out, it is the main branch."
    )
    start_at = serializers.DateTimeField(help_text="The `start` of one of the doctor's slots.")
    reason = serializers.CharField(required=False, allow_blank=True, default="", max_length=250)


class MoveSerializer(serializers.Serializer):
    start_at = serializers.DateTimeField(help_text="The `start` of one of the doctor's slots.")
    reason = serializers.CharField(required=False, allow_blank=True, default="", max_length=250)


class CancelSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, default="", max_length=250)


# ------------------------------------------------------------------ medical records


class DiagnosisSerializer(serializers.ModelSerializer):
    icd10 = name_of("coded.code", allow_null=True)
    text = serializers.SerializerMethodField()

    class Meta:
        model = ConsultationDiagnosis
        fields = ["icd10", "text", "certainty"]

    def get_text(self, row) -> str:
        return row.text or (row.coded.title if row.coded else "")


class ConsultationSerializer(serializers.ModelSerializer):
    """Only signed notes are ever given out. A draft is a doctor still thinking."""

    doctor_name = name_of("doctor.display_name")
    diagnoses = DiagnosisSerializer(many=True, read_only=True)

    class Meta:
        model = Consultation
        fields = [
            "id",
            "number",
            "patient",
            "doctor",
            "doctor_name",
            "branch",
            "department",
            "appointment",
            "kind",
            "seen_at",
            "chief_complaint",
            "history_present",
            "past_history",
            "family_history",
            "personal_history",
            "examination",
            "clinical_note",
            "advice",
            "referral_to",
            "referral_note",
            "follow_up_on",
            "follow_up_note",
            "diagnoses",
            "status",
            "signed_at",
            "amendment_reason",
            "updated_at",
        ]


class PrescriptionItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = PrescriptionItem
        fields = [
            "medicine",
            "written_as",
            "generic_name",
            "dose",
            "frequency",
            "duration",
            "route",
            "instructions",
            "quantity",
        ]


class PrescriptionSerializer(serializers.ModelSerializer):
    doctor_name = name_of("doctor.display_name")
    items = PrescriptionItemSerializer(many=True, read_only=True)

    class Meta:
        model = Prescription
        fields = [
            "id",
            "number",
            "patient",
            "doctor",
            "doctor_name",
            "consultation",
            "written_at",
            "note",
            "items",
            "is_dispensed",
            "dispensed_at",
            "updated_at",
        ]


class VitalsSerializer(serializers.ModelSerializer):
    class Meta:
        model = Vitals
        fields = [
            "id",
            "patient",
            "consultation",
            "admission",
            "taken_at",
            "systolic",
            "diastolic",
            "pulse",
            "temperature",
            "respiratory_rate",
            "spo2",
            "weight_kg",
            "height_cm",
            "blood_sugar",
            "blood_sugar_timing",
            "note",
            "updated_at",
        ]


class AdmissionSerializer(serializers.ModelSerializer):
    consultant_name = name_of("consultant.display_name")
    department_name = name_of("department.name")

    class Meta:
        model = Admission
        fields = [
            "id",
            "number",
            "patient",
            "branch",
            "department",
            "department_name",
            "consultant",
            "consultant_name",
            "status",
            "reason",
            "provisional_diagnosis",
            "admitted_at",
            "expected_discharge_on",
            "discharged_at",
            "outcome",
            "updated_at",
        ]


# ----------------------------------------------------------------------- laboratory


class LabTestSerializer(serializers.ModelSerializer):
    section_name = name_of("section.name")

    class Meta:
        model = LabTest
        fields = ["id", "code", "name", "section_name", "specimen", "turnaround_hours", "preparation"]


class LabOrderItemSerializer(serializers.ModelSerializer):
    code = name_of("test.code")
    name = name_of("test.name")

    class Meta:
        model = LabOrderItem
        fields = ["test", "code", "name", "is_cancelled"]


class LabResultSerializer(serializers.ModelSerializer):
    test_name = name_of("test.name")
    parameter = name_of("parameter.name")
    value = serializers.CharField(source="entry_value", read_only=True)

    class Meta:
        model = LabResult
        fields = [
            "test",
            "test_name",
            "parameter",
            "value",
            "unit",
            "range_printed",
            "range_low",
            "range_high",
            "flag",
            "note",
            "amended_at",
            "amendment_reason",
        ]


class LabOrderSerializer(serializers.ModelSerializer):
    doctor_name = name_of("doctor.display_name", allow_null=True)
    tests = LabOrderItemSerializer(source="items", many=True, read_only=True)
    results = serializers.SerializerMethodField(help_text="Null until the report is released.")
    has_critical = serializers.SerializerMethodField(help_text="Null until the report is released.")

    class Meta:
        model = LabOrder
        fields = [
            "id",
            "number",
            "patient",
            "branch",
            "doctor",
            "doctor_name",
            "consultation",
            "urgency",
            "status",
            "ordered_at",
            "collected_at",
            "due_at",
            "released_at",
            "tests",
            "has_critical",
            "results",
            "updated_at",
        ]

    @extend_schema_field(LabResultSerializer(many=True, allow_null=True))
    def get_results(self, order):
        if not order.is_released:
            return None
        rows = [row for row in order.results.all() if row.has_value]
        return LabResultSerializer(rows, many=True).data

    def get_has_critical(self, order) -> bool | None:
        return order.has_critical if order.is_released else None


# -------------------------------------------------------------------------- billing


class BillLineSerializer(serializers.ModelSerializer):
    class Meta:
        model = BillLine
        fields = [
            "description",
            "service",
            "doctor",
            "charged_on",
            "quantity",
            "unit_price",
            "gross",
            "discount",
            "tax",
            "amount",
        ]


class BillSerializer(serializers.ModelSerializer):
    patient_name = name_of("patient.full_name")

    class Meta:
        model = Bill
        fields = [
            "id",
            "number",
            "kind",
            "status",
            "patient",
            "patient_name",
            "branch",
            "admission",
            "issued_at",
            "cancelled_at",
            "cancel_reason",
            "gross",
            "discount",
            "tax",
            "total",
            "credited",
            "payer_share",
            "paid",
            "due",
            "updated_at",
        ]


class WholeBillSerializer(BillSerializer):
    lines = BillLineSerializer(many=True, read_only=True)

    class Meta(BillSerializer.Meta):
        fields = [*BillSerializer.Meta.fields, "lines"]


class ReceiptPartSerializer(serializers.ModelSerializer):
    mode = name_of("mode.name")

    class Meta:
        model = ReceiptPart
        fields = ["mode", "amount", "reference"]


class ReceiptSerializer(serializers.ModelSerializer):
    patient_name = name_of("patient.full_name")
    parts = ReceiptPartSerializer(many=True, read_only=True)
    is_void = serializers.SerializerMethodField()

    class Meta:
        model = Receipt
        fields = [
            "id",
            "number",
            "kind",
            "patient",
            "patient_name",
            "branch",
            "bill",
            "admission",
            "amount",
            "parts",
            "taken_at",
            "is_void",
            "voided_at",
            "void_reason",
            "updated_at",
        ]

    def get_is_void(self, receipt) -> bool:
        return receipt.voided_at is not None


# ---------------------------------------------------------------------------- stock


class ItemSerializer(serializers.ModelSerializer):
    category_name = name_of("category.name")
    unit_name = name_of("unit.name", allow_null=True)

    class Meta:
        model = Item
        fields = ["id", "code", "name", "category", "category_name", "unit_name", "barcode", "updated_at"]


class ItemLevelSerializer(serializers.ModelSerializer):
    item_name = name_of("item.name")
    store_name = name_of("store.name")

    class Meta:
        model = ItemLevel
        fields = [
            "id",
            "item",
            "item_name",
            "store",
            "store_name",
            "quantity",
            "min_level",
            "unit_cost",
            "updated_at",
        ]


class MedicineSerializer(serializers.ModelSerializer):
    class Meta:
        model = Medicine
        fields = [
            "id",
            "brand_name",
            "generic_name",
            "strength",
            "dose_form",
            "manufacturer",
            "code",
            "barcode",
            "units_per_pack",
            "is_controlled",
            "updated_at",
        ]


class MedicineStockSerializer(serializers.ModelSerializer):
    medicine = serializers.IntegerField(source="batch.medicine_id", read_only=True)
    medicine_name = name_of("batch.medicine.brand_name")
    store_name = name_of("store.name")
    batch_no = name_of("batch.batch_no")
    expires_on = serializers.DateField(source="batch.expires_on", read_only=True)
    sale_price = serializers.DecimalField(
        source="batch.sale_price", max_digits=14, decimal_places=2, read_only=True
    )

    class Meta:
        model = StockLevel
        fields = [
            "id",
            "medicine",
            "medicine_name",
            "store",
            "store_name",
            "batch_no",
            "expires_on",
            "quantity",
            "sale_price",
            "updated_at",
        ]
