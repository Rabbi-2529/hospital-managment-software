"""How each list can be narrowed.

Links are filtered by number and not by looking the other record up: the rows being filtered
are already this hospital's, so somebody else's number only finds nothing.
"""

import django_filters as f

from apps.appointments.models import Appointment, AppointmentStatus
from apps.billing.models import Bill, BillStatus, Receipt, ReceiptKind
from apps.ipd.models import AdmissionStatus
from apps.lab.models import OrderStatus
from apps.patients.models import Patient


class Changed(f.FilterSet):
    updated_since = f.IsoDateTimeFilter(
        field_name="updated_at",
        lookup_expr="gte",
        label="Changed at or after this time. With `ordering=updated_at` it is how to keep a copy up to date.",
    )


class ByPatient(Changed):
    patient = f.NumberFilter(field_name="patient_id", label="The patient's id.")


class SearchFilter(f.FilterSet):
    search = f.CharFilter(method="look", label="Part of a name or code.")
    looks_in = ("name", "code")

    def look(self, rows, _name, words):
        from django.db.models import Q

        wanted = Q()
        for field in self.looks_in:
            wanted |= Q(**{f"{field}__icontains": words.strip()})
        return rows.filter(wanted)


class DepartmentFilter(SearchFilter):
    branch = f.NumberFilter(field_name="branch_id", label="The branch's id.")


class ServiceFilter(SearchFilter):
    category = f.NumberFilter(field_name="category_id", label="The category's id.")


class DoctorFilter(SearchFilter):
    looks_in = ("user__full_name", "code")
    department = f.NumberFilter(field_name="department_id", label="The department's id.")
    takes_appointments = f.BooleanFilter()


class PatientFilter(Changed):
    search = f.CharFilter(method="look", label="Part of a name, MRN or phone number, or a whole national ID.")
    mrn = f.CharFilter(lookup_expr="iexact", label="The whole patient number.")
    phone = f.CharFilter(lookup_expr="exact", label="The whole phone number, as it was typed in.")

    class Meta:
        model = Patient
        fields = ["gender"]

    def look(self, rows, _name, words):
        return rows.search(words)


class AppointmentFilter(ByPatient):
    doctor = f.NumberFilter(field_name="doctor_id", label="The doctor's id.")
    branch = f.NumberFilter(field_name="branch_id", label="The branch's id.")
    status = f.MultipleChoiceFilter(choices=AppointmentStatus.choices, label="One or more states.")
    date = f.DateFilter(field_name="start_at", lookup_expr="date", label="On this day.")
    date_from = f.DateFilter(field_name="start_at", lookup_expr="date__gte", label="On or after this day.")
    date_to = f.DateFilter(field_name="start_at", lookup_expr="date__lte", label="On or before this day.")

    class Meta:
        model = Appointment
        fields = []


class ConsultationFilter(ByPatient):
    doctor = f.NumberFilter(field_name="doctor_id", label="The doctor's id.")
    date_from = f.DateFilter(field_name="seen_at", lookup_expr="date__gte", label="On or after this day.")
    date_to = f.DateFilter(field_name="seen_at", lookup_expr="date__lte", label="On or before this day.")


class PrescriptionFilter(ByPatient):
    consultation = f.NumberFilter(field_name="consultation_id", label="The consultation's id.")
    is_dispensed = f.BooleanFilter()


class VitalsFilter(ByPatient):
    admission = f.NumberFilter(field_name="admission_id", label="The admission's id.")


class AdmissionFilter(ByPatient):
    status = f.MultipleChoiceFilter(choices=AdmissionStatus.choices, label="One or more states.")


class LabOrderFilter(ByPatient):
    status = f.MultipleChoiceFilter(choices=OrderStatus.choices, label="One or more states.")
    number = f.CharFilter(lookup_expr="iexact", label="The whole order number.")


class BillFilter(ByPatient):
    status = f.ChoiceFilter(
        choices=[(value, label) for value, label in BillStatus.choices if value != BillStatus.DRAFT]
    )
    number = f.CharFilter(lookup_expr="iexact", label="The whole bill number.")
    owing = f.BooleanFilter(method="owes", label="True for bills with something left to pay.")
    date_from = f.DateFilter(field_name="issued_at", lookup_expr="date__gte", label="On or after this day.")
    date_to = f.DateFilter(field_name="issued_at", lookup_expr="date__lte", label="On or before this day.")

    class Meta:
        model = Bill
        fields = ["kind"]

    def owes(self, rows, _name, wanted):
        return rows.owing() if wanted else rows.exclude(pk__in=rows.owing().values("pk"))


class ReceiptFilter(ByPatient):
    kind = f.ChoiceFilter(choices=ReceiptKind.choices)
    bill = f.NumberFilter(field_name="bill_id", label="The bill's id.")
    date_from = f.DateFilter(field_name="taken_at", lookup_expr="date__gte", label="On or after this day.")
    date_to = f.DateFilter(field_name="taken_at", lookup_expr="date__lte", label="On or before this day.")

    class Meta:
        model = Receipt
        fields = []


class ItemFilter(Changed, SearchFilter):
    looks_in = ("name", "code", "barcode")
    category = f.NumberFilter(field_name="category_id", label="The category's id.")


class ItemLevelFilter(Changed):
    item = f.NumberFilter(field_name="item_id", label="The item's id.")
    store = f.NumberFilter(field_name="store_id", label="The store's id.")


class MedicineFilter(Changed, SearchFilter):
    looks_in = ("brand_name", "generic_name", "code", "barcode")


class MedicineStockFilter(Changed):
    medicine = f.NumberFilter(field_name="batch__medicine_id", label="The medicine's id.")
    store = f.NumberFilter(field_name="store_id", label="The store's id.")
    expires_before = f.DateFilter(
        field_name="batch__expires_on", lookup_expr="lt", label="Running out before this day."
    )
