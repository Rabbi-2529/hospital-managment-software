"""The endpoints.

They read through the same scoped managers as the pages and write through the same services,
so a booking made here is refused for the same reasons as one made at the desk.
"""

from django.contrib.auth import authenticate, user_logged_in
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import exceptions, mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.appointments import services as desk
from apps.appointments.models import Appointment, AppointmentSource
from apps.appointments.slots import slots_for
from apps.billing.models import Bill, BillStatus, Receipt
from apps.core.throttle import address_of, allow, forget
from apps.emr.models import Consultation, Prescription, Vitals
from apps.inventory.models import Item, ItemLevel
from apps.ipd.models import Admission
from apps.lab.models import LabOrder, LabTest
from apps.masters.models import Branch, Department, Medicine, Service
from apps.patients.models import Patient
from apps.patients.services import find_duplicates, register_patient
from apps.pharmacy.models import StockLevel
from apps.staff.models import Doctor

from . import filters as narrow
from . import keys
from . import serializers as show
from .base import HospitalOpen, HospitalView, Refused, person, problem, refuse_if_closed
from .scopes import scopes_for

TIMES = ["id", "created_at", "updated_at"]


# ---------------------------------------------------------------------- signing in


class SignInView(HospitalView, APIView):
    """Swap a member of staff's email and password for tokens.

    Refusals are answered and not raised: raising would roll back the note of the failed try.
    """

    authentication_classes = permission_classes = throttle_classes = ()

    @extend_schema(
        tags=["Signing in"],
        summary="Sign in as a member of staff",
        auth=[],
        request=show.SignInSerializer,
        responses={200: show.PairSerializer},
    )
    def post(self, request):
        sent = show.SignInSerializer(data=request.data)
        sent.is_valid(raise_exception=True)
        email, address = sent.validated_data["email"].lower(), address_of(request)
        tries = (
            allow(f"api-sign-in:{address}", times=30, seconds=900),
            allow(f"api-sign-in:{address}:{email}", times=8, seconds=900),
            # From anywhere. Higher, or a stranger could keep somebody out with a few wrong tries.
            allow(f"api-sign-in:{email}", times=40, seconds=900),
        )
        if not all(tries):
            response = Response(
                problem("throttled", _("Too many tries. Wait a quarter of an hour.")),
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
            response["Retry-After"] = "900"
            return response
        user = authenticate(request._request, username=email, password=sent.validated_data["password"])
        if user is None or user.tenant_id is None:
            return Response(
                problem("wrong_password", _("That email address and password do not match an account.")),
                status=status.HTTP_401_UNAUTHORIZED,
            )
        refuse_if_closed(user.tenant)
        forget(f"api-sign-in:{address}:{email}")
        user_logged_in.send(sender=type(user), request=request._request, user=user)
        return Response(
            keys.sign_in(user, device=sent.validated_data.get("device", ""), address=address_of(request))
        )


class RefreshView(HospitalView, APIView):
    authentication_classes = permission_classes = throttle_classes = ()

    @extend_schema(
        tags=["Signing in"],
        summary="Get a new pair of tokens",
        description=(
            "A refresh token is good for one use. Using one a second time signs the app out, since it "
            "means the token was copied. So keep the new one before using it, and refresh once at a time."
        ),
        auth=[],
        request=show.RefreshSerializer,
        responses={200: show.PairSerializer},
    )
    def post(self, request):
        sent = show.RefreshSerializer(data=request.data)
        sent.is_valid(raise_exception=True)
        try:
            pair = keys.refresh(sent.validated_data["refresh"])
        except keys.NotKnown:
            pair = None
        if pair is None:
            # Answered, not raised: what `refresh` wrote about a token used twice has to stay.
            return Response(
                problem("not_authenticated", _("Sign in again.")), status=status.HTTP_401_UNAUTHORIZED
            )
        return Response(pair)


class SignOutView(HospitalView, APIView):
    permission_classes = (HospitalOpen,)

    def check_permissions(self, request):
        # Leaving is allowed when nothing else is.
        if not request.user:
            self.permission_denied(request)

    @extend_schema(
        tags=["Signing in"],
        summary="Sign out",
        request=None,
        responses={204: None},
        description="Tokens only.",
    )
    def post(self, request):
        session = getattr(request.user, "api_session", None)
        if session is None:
            raise exceptions.PermissionDenied(_("A key is switched off in the settings."), "not_allowed")
        keys.sign_out(session)
        return Response(status=status.HTTP_204_NO_CONTENT)


class WhoView(HospitalView, APIView):
    permission_classes = (HospitalOpen,)

    @extend_schema(
        tags=["Signing in"], summary="Who is calling, and what they may do", responses=show.WhoSerializer
    )
    def get(self, request):
        holder = request.user
        is_key = person(request) is None
        return Response(
            {
                "kind": "key" if is_key else "user",
                "name": holder.full_name,
                "email": None if is_key else holder.email,
                "hospital": request.hospital.name,
                "hospital_slug": request.hospital.slug,
                "read_only": request.hospital.is_read_only,
                "scopes": scopes_for(holder),
            }
        )


def nothing_here(request, *args, **kwargs):
    return JsonResponse(problem("not_found", _("There is nothing at this address.")), status=404)


# -------------------------------------------------------------------------- lists


class Lists(HospitalView, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """A list and each thing on it. `rows` finds them; `perms` says who may ask."""

    perms = {}
    rows = None
    lookup_value_regex = r"[0-9]+"

    def get_queryset(self):
        return type(self).rows()


def tagged(tag, thing, things=None, **more):
    """Names for the two calls every list has."""
    things = things or f"{thing}s"
    return extend_schema_view(
        list=extend_schema(tags=[tag], summary=f"List {things}"),
        retrieve=extend_schema(tags=[tag], summary=f"Get one {thing}"),
        **{name: extend_schema(tags=[tag], summary=summary) for name, summary in more.items()},
    )


def reading(permission, *more):
    return dict.fromkeys(("list", "retrieve", *more), permission)


@tagged("Directory", "branch", "branches")
class BranchViewSet(Lists):
    perms = reading("masters.view_branch")
    serializer_class = show.BranchSerializer
    ordering_fields, ordering = ["id", "name"], ["-is_main", "name"]

    def rows():
        return Branch.objects.usable()


@tagged("Directory", "department")
class DepartmentViewSet(Lists):
    perms = reading("masters.view_department")
    serializer_class = show.DepartmentSerializer
    filterset_class = narrow.DepartmentFilter
    ordering_fields, ordering = ["id", "name"], ["name"]

    def rows():
        return Department.objects.filter(is_active=True)


@tagged("Directory", "service")
class ServiceViewSet(Lists):
    perms = reading("masters.view_service")
    serializer_class = show.ServiceSerializer
    filterset_class = narrow.ServiceFilter
    ordering_fields, ordering = ["id", "name", "code"], ["name"]

    def rows():
        return Service.objects.filter(is_active=True).select_related("category")


@tagged("Directory", "doctor")
class DoctorViewSet(Lists):
    perms = reading("staff.view_doctor") | {"slots": "appointments.view_appointment"}
    serializer_class = show.DoctorSerializer
    filterset_class = narrow.DoctorFilter
    ordering_fields, ordering = TIMES, ["user__full_name"]

    def rows():
        return Doctor.objects.usable().select_related("user", "department", "designation")

    @extend_schema(
        tags=["Appointments"],
        summary="A doctor's times on one day",
        description="Full and past times are listed too, with `is_open` false.",
        parameters=[
            OpenApiParameter("date", OpenApiTypes.DATE, description="Today if left out."),
            OpenApiParameter("branch", OpenApiTypes.INT, description="Only clinics at this branch."),
        ],
        responses=show.SlotSerializer(many=True),
    )
    @action(detail=True, pagination_class=None, filterset_class=None, filter_backends=[])
    def slots(self, request, pk=None):
        doctor = self.get_object()
        day, branch = timezone.localdate(), None
        if request.query_params.get("date"):
            day = self._day(request.query_params["date"])
        if request.query_params.get("branch"):
            branch = self._branch(request.query_params["branch"])
        found = slots_for(doctor, day, branch) if doctor.takes_appointments else []
        return Response(show.SlotSerializer(found, many=True).data)

    def _day(self, text):
        from rest_framework.fields import DateField

        try:
            return DateField().to_internal_value(text)
        except exceptions.ValidationError as exc:
            raise exceptions.ValidationError({"date": exc.detail}) from exc

    def _branch(self, text):
        branch = Branch.objects.usable().filter(pk=text).first() if text.isdecimal() else None
        if branch is None:
            raise exceptions.ValidationError({"branch": [_("There is no such branch.")]})
        return branch


def branch_or_main(data):
    branch = data.pop("branch", None) or Branch.objects.usable().order_by("-is_main", "pk").first()
    if branch is None:
        raise Refused(_("Add a branch first."))
    return branch


# ------------------------------------------------------------------------- patients


@tagged(
    "Patients",
    "patient",
    create="Register a patient",
    partial_update="Change a patient's details",
)
class PatientViewSet(mixins.CreateModelMixin, mixins.UpdateModelMixin, Lists):
    """Records merged into another are left out of the list. Asked for by number, one says which
    record took its place in `merged_into`."""

    http_method_names = ["get", "post", "patch", "head", "options"]
    perms = reading("patients.view_patient") | {
        "create": "patients.add_patient",
        "partial_update": "patients.change_patient",
        "allergies": "patients.view_patientallergy",
        "conditions": "patients.view_chroniccondition",
    }
    serializer_class = show.PatientSerializer
    filterset_class = narrow.PatientFilter
    ordering_fields, ordering = [*TIMES, "full_name"], ["-id"]

    def rows():
        return Patient.objects.filter(Q(is_deleted=False) | Q(is_merged=True))

    def get_queryset(self):
        rows = super().get_queryset()
        return rows.active() if self.action == "list" else rows

    @extend_schema(
        tags=["Patients"],
        summary="Register a patient",
        description=(
            "Answers 409 with `matches` when somebody like them is there already: the same national "
            "ID, phone number or name. Use that record, or send `confirm_duplicate` to register them "
            "all the same. Families share a phone, so a match is a question and not an error."
        ),
    )
    def create(self, request, *args, **kwargs):
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        data = dict(serializer.validated_data)
        sure, branch = data.pop("confirm_duplicate", False), branch_or_main(data)
        if not sure:
            self._look_for_them(data)
        serializer.instance = register_patient(
            tenant=self.request.hospital, branch=branch, actor=person(self.request), **data
        )

    def _look_for_them(self, data):
        found = find_duplicates(
            tenant=self.request.hospital,
            **{name: data.get(name) or "" for name in ("full_name", "phone", "nid")},
            date_of_birth=data.get("date_of_birth"),
        )
        if found:
            # Somebody who may register and not read is told that there is one, not who.
            sees = self.request.user.has_perm("patients.view_patient")
            matches = [
                {"id": match.patient.pk, "mrn": match.patient.mrn, "full_name": match.patient.full_name}
                | {"why": str(match.reason)}
                for match in found
            ]
            raise Refused(
                _("Somebody like them is registered already."),
                "possible_duplicate",
                {"matches": matches if sees else []},
            )

    def perform_update(self, serializer):
        if serializer.instance.is_merged:
            raise Refused(_("This record was merged into another. Change that one."), "merged")
        serializer.validated_data.pop("confirm_duplicate", None)
        for name, value in serializer.validated_data.items():
            setattr(serializer.instance, name, value)
        serializer.instance.full_clean(exclude=["tenant", "mrn"])
        serializer.save()

    @extend_schema(tags=["Patients"], summary="What a patient is allergic to")
    @action(detail=True, serializer_class=show.AllergySerializer, pagination_class=None, filterset_class=None)
    def allergies(self, request, pk=None):
        return Response(self.get_serializer(self.get_object().allergies.all(), many=True).data)

    @extend_schema(tags=["Patients"], summary="A patient's long-term conditions")
    @action(
        detail=True, serializer_class=show.ConditionSerializer, pagination_class=None, filterset_class=None
    )
    def conditions(self, request, pk=None):
        rows = self.get_object().conditions.select_related("diagnosis")
        return Response(self.get_serializer(rows, many=True).data)


# --------------------------------------------------------------------- appointments


@tagged("Appointments", "appointment")
class AppointmentViewSet(Lists):
    perms = reading("appointments.view_appointment") | {
        "create": "appointments.add_appointment",
        "reschedule": "appointments.change_appointment",
        "cancel": "appointments.change_appointment",
    }
    serializer_class = show.AppointmentSerializer
    filterset_class = narrow.AppointmentFilter
    ordering_fields, ordering = [*TIMES, "start_at"], ["-start_at"]

    def rows():
        return Appointment.objects.select_related("patient", "doctor__user", "branch")

    def read(self, serializer_class):
        sent = serializer_class(data=self.request.data, context=self.get_serializer_context())
        sent.is_valid(raise_exception=True)
        return dict(sent.validated_data)

    def answer(self, appointment, status=status.HTTP_200_OK):
        row = self.get_queryset().get(pk=appointment.pk)
        return Response(self.get_serializer(row).data, status=status)

    @extend_schema(
        tags=["Appointments"],
        summary="Book an appointment",
        description=(
            "Answers 409 when the time is full, past or not one of the doctor's, or when the patient "
            "is booked with them that day already. So sending it again after no answer is safe."
        ),
        request=show.BookingSerializer,
        responses={201: show.AppointmentSerializer},
    )
    def create(self, request):
        data = self.read(show.BookingSerializer)
        actor = person(request)
        source = AppointmentSource.COUNTER if actor else AppointmentSource.API
        with rules_apply():
            made = desk.book(
                tenant=request.hospital, branch=branch_or_main(data), actor=actor, source=source, **data
            )
        return self.answer(made, status.HTTP_201_CREATED)

    def _locked(self):
        """Two calls about one appointment take turns."""
        found = self.get_object()
        return Appointment.objects.select_for_update(of=("self",)).get(pk=found.pk)

    @extend_schema(
        tags=["Appointments"], summary="Move an appointment", request=show.MoveSerializer, filters=False
    )
    @action(detail=True, methods=["post"])
    def reschedule(self, request, pk=None):
        data = self.read(show.MoveSerializer)
        with rules_apply():
            return self.answer(desk.reschedule(self._locked(), actor=person(request), **data))

    @extend_schema(
        tags=["Appointments"], summary="Cancel an appointment", request=show.CancelSerializer, filters=False
    )
    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        data = self.read(show.CancelSerializer)
        with rules_apply():
            appointment = self._locked()
            if appointment.status == "cancelled":
                return self.answer(appointment)  # asked twice: it is as they want it
            if appointment.is_closed:
                raise Refused(_("That appointment is finished and cannot be cancelled."))
            return self.answer(desk.cancel(appointment, actor=person(request), **data))


class rules_apply:
    """What a service refuses is a 409 here, and undone."""

    def __enter__(self):
        self.block = transaction.atomic()
        self.block.__enter__()

    def __exit__(self, kind, exc, trace):
        self.block.__exit__(kind, exc, trace)
        if isinstance(exc, DjangoValidationError):
            raise Refused(exc) from exc


# ------------------------------------------------------------------ medical records


@tagged("Medical records", "signed consultation note")
class ConsultationViewSet(Lists):
    perms = reading("emr.view_consultation")
    serializer_class = show.ConsultationSerializer
    filterset_class = narrow.ConsultationFilter
    ordering_fields, ordering = [*TIMES, "seen_at"], ["-seen_at"]

    def rows():
        rows = Consultation.objects.alive().signed()
        return rows.select_related("doctor__user").prefetch_related("diagnoses__coded")


@tagged("Medical records", "prescription")
class PrescriptionViewSet(Lists):
    perms = reading("emr.view_prescription")
    serializer_class = show.PrescriptionSerializer
    filterset_class = narrow.PrescriptionFilter
    ordering_fields, ordering = [*TIMES, "written_at"], ["-written_at"]

    def rows():
        signed = Consultation.objects.alive().signed().values("pk")
        rows = Prescription.objects.filter(consultation__in=signed)
        return rows.select_related("doctor__user").prefetch_related("items")


@tagged("Medical records", "set of vital signs", "vital signs")
class VitalsViewSet(Lists):
    perms = reading("emr.view_vitals")
    serializer_class = show.VitalsSerializer
    filterset_class = narrow.VitalsFilter
    ordering_fields, ordering = [*TIMES, "taken_at"], ["-taken_at"]

    def rows():
        return Vitals.objects.all()


@tagged("Medical records", "admission")
class AdmissionViewSet(Lists):
    perms = reading("ipd.view_admission")
    serializer_class = show.AdmissionSerializer
    filterset_class = narrow.AdmissionFilter
    ordering_fields, ordering = [*TIMES, "admitted_at"], ["-admitted_at"]

    def rows():
        return Admission.objects.select_related("consultant__user", "department")


# ----------------------------------------------------------------------- laboratory


@tagged("Laboratory", "test the laboratory does", "tests the laboratory does")
class LabTestViewSet(Lists):
    perms = reading("lab.view_labtest")
    serializer_class = show.LabTestSerializer
    filterset_class = narrow.SearchFilter
    ordering_fields, ordering = ["id", "name", "code"], ["name"]

    def rows():
        return LabTest.objects.filter(is_active=True).select_related("section")


@tagged("Laboratory", "laboratory order")
class LabOrderViewSet(Lists):
    """`results` is null until the laboratory has released the report."""

    perms = reading("lab.view_laborder")
    serializer_class = show.LabOrderSerializer
    filterset_class = narrow.LabOrderFilter
    ordering_fields, ordering = [*TIMES, "ordered_at", "released_at"], ["-ordered_at"]

    def rows():
        return LabOrder.objects.select_related("doctor__user").prefetch_related(
            "items__test", "results__test", "results__parameter"
        )


# -------------------------------------------------------------------------- billing


@tagged("Billing", "issued bill")
class BillViewSet(Lists):
    """Drafts are left out: a bill has no number and no amount to pay until it is issued."""

    perms = reading("billing.view_bill")
    filterset_class = narrow.BillFilter
    ordering_fields, ordering = [*TIMES, "issued_at"], ["-issued_at"]

    def rows():
        return Bill.objects.exclude(status=BillStatus.DRAFT).select_related("patient")

    def get_serializer_class(self):
        return show.BillSerializer if self.action == "list" else show.WholeBillSerializer


@tagged("Billing", "receipt")
class ReceiptViewSet(Lists):
    perms = reading("billing.view_receipt")
    serializer_class = show.ReceiptSerializer
    filterset_class = narrow.ReceiptFilter
    ordering_fields, ordering = [*TIMES, "taken_at"], ["-taken_at"]

    def rows():
        return Receipt.objects.select_related("patient").prefetch_related("parts__mode")


# ---------------------------------------------------------------------------- stock


@tagged("Stock", "item the store keeps", "items the store keeps")
class ItemViewSet(Lists):
    perms = reading("inventory.view_item")
    serializer_class = show.ItemSerializer
    filterset_class = narrow.ItemFilter
    ordering_fields, ordering = [*TIMES, "name"], ["name"]

    def rows():
        return Item.objects.filter(is_active=True).select_related("category", "unit")


@tagged("Stock", "item's stock in one store", "stock in the store")
class ItemLevelViewSet(Lists):
    perms = reading("inventory.view_itemlevel")
    serializer_class = show.ItemLevelSerializer
    filterset_class = narrow.ItemLevelFilter
    ordering_fields, ordering = [*TIMES, "quantity"], ["item__name"]

    def rows():
        return ItemLevel.objects.select_related("item", "store")


@tagged("Stock", "medicine")
class MedicineViewSet(Lists):
    perms = reading("masters.view_medicine")
    serializer_class = show.MedicineSerializer
    filterset_class = narrow.MedicineFilter
    ordering_fields, ordering = [*TIMES, "brand_name"], ["brand_name"]

    def rows():
        return Medicine.objects.filter(is_active=True)


@tagged("Stock", "batch of a medicine in one store", "stock in the pharmacy")
class MedicineStockViewSet(Lists):
    perms = reading("pharmacy.view_stocklevel")
    serializer_class = show.MedicineStockSerializer
    filterset_class = narrow.MedicineStockFilter
    ordering_fields, ordering = [*TIMES, "quantity"], ["batch__expires_on"]

    def rows():
        return StockLevel.objects.filter(quantity__gt=0).select_related("batch__medicine", "store")
