"""The inpatient screens: the bed board, one patient's file, the bill and the gate.

The patient's file is one page in tabs. Every form on it posts to a small view of its
own, and a form that is refused comes back on the same tab with what was typed still in
it: a nurse who wrote six lines should not have to write them twice because a date was
wrong.
"""

from datetime import date, datetime, timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Prefetch
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django.views.generic import TemplateView, View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardPermissionMixin
from apps.emergency.models import EmergencyVisit
from apps.emergency.services import admitted as leave_emergency
from apps.emr.forms import VitalsForm
from apps.emr.models import COMMON_FREQUENCIES, Consultation
from apps.masters.models import Bed, Ward
from apps.patients.models import Patient
from apps.staff.models import Doctor
from apps.theatre.models import Surgery

from . import billing, leaving, models, services, ward
from .forms import (
    AdmissionForm,
    ChargeForm,
    ConsentForm,
    DeathForm,
    DietForm,
    DischargeForm,
    FluidForm,
    MedicineOrderForm,
    NursingNoteForm,
    ReserveForm,
    RoundForm,
    SummaryForm,
    TransferForm,
)
from .models import (
    Admission,
    AdmissionSource,
    AdmissionStatus,
    BedStay,
    DeathRecord,
    DischargeSummary,
    DoseStatus,
    FluidEntry,
    IpdCharge,
    MedicationDose,
    MedicationOrder,
    Outcome,
)

VIEW_PERM = "ipd.view_admission"


def _admission(pk):
    return get_object_or_404(
        Admission.objects.select_related(
            "patient", "branch", "department", "consultant__user", "consultation"
        ).prefetch_related(
            Prefetch("stays", BedStay.objects.select_related("bed__room__ward", "bed__bed_type", "moved_by"))
        ),
        pk=pk,
    )


def _say(request, exc):
    for message in exc.messages:
        messages.error(request, message)


# ------------------------------------------------------------------- the board


def _board_context(request):
    ward_id = request.GET.get("ward") or ""
    chosen = Ward.objects.filter(pk=ward_id).first() if ward_id.isdigit() else None
    user = request.user
    return {
        **services.board(branch=request.branch, ward=chosen),
        "chosen_ward": chosen,
        "can_admit": user.has_perm("ipd.add_admission"),
        "can_manage": user.has_perm("ipd.manage_bedstay"),
        "now": timezone.now(),
    }


class BoardView(DashboardPermissionMixin, TemplateView):
    """Every bed and who is in it. Redraws itself, because nobody presses refresh."""

    template_name = "ipd/board.html"
    permission_required = VIEW_PERM
    page_title = _("Bed board")
    active_menu = "bed_board"

    def get_context_data(self, **kwargs):
        wards = Ward.objects.active()
        if self.request.branch is not None:
            wards = wards.filter(floor__block__branch=self.request.branch)
        return {
            **super().get_context_data(**kwargs),
            **_board_context(self.request),
            "ward_choices": list(wards.order_by("name")),
        }


class BoardBedsView(DashboardPermissionMixin, View):
    """Just the beds, for the board to swap in every few seconds."""

    permission_required = VIEW_PERM

    def get(self, request):
        return render(request, "ipd/_board_beds.html", _board_context(request))


class BedActionView(DashboardPermissionMixin, View):
    permission_required = "ipd.manage_bedstay"

    def post(self, request, pk):
        bed = get_object_or_404(Bed.objects.active(), pk=pk)
        action = request.POST.get("action", "")
        try:
            if action == "reserve":
                form = ReserveForm(request.POST, tenant=request.tenant)
                if not form.is_valid():
                    raise ValidationError(_("Say who the bed is for."))
                services.reserve_bed(bed, actor=request.user, **form.cleaned_data)
            else:
                services.move_bed(bed, action, actor=request.user)
        except ValidationError as exc:
            _say(request, exc)
        else:
            messages.success(request, _("%(bed)s updated.") % {"bed": bed})
        target = reverse("ipd:board")
        chosen = request.POST.get("ward") or ""
        return redirect(f"{target}?ward={chosen}" if chosen.isdigit() else target)


# ------------------------------------------------------------------- admissions


class AdmissionTable(ServerSideDataTableView):
    model = Admission
    permission_required = VIEW_PERM
    export_filename = "admissions"
    default_order = ("-admitted_at",)
    columns = [
        DataTableColumn("number", title="No."),
        DataTableColumn("patient", field="patient__full_name", title="Patient"),
        DataTableColumn("mrn", field="patient__mrn", title="MRN"),
        DataTableColumn(
            "bed",
            title="Bed",
            searchable=False,
            orderable=False,
            render=lambda o, v: str(o.last_bed or ""),
        ),
        DataTableColumn("consultant", field="consultant__user__full_name", title="Under"),
        DataTableColumn("admitted_at", title="Admitted"),
        DataTableColumn("discharged_at", title="Left"),
        DataTableColumn(
            "status",
            title="Status",
            render=lambda o, v: {"label": o.get_status_display(), "css": o.status_class},
        ),
        DataTableColumn(
            "actions",
            searchable=False,
            orderable=False,
            title="",
            render=lambda o, v: reverse("ipd:detail", kwargs={"pk": o.pk}),
        ),
    ]

    def get_base_queryset(self):
        queryset = Admission.objects.select_related("patient", "consultant__user").prefetch_related(
            "stays__bed__room__ward"
        )
        status = self.request.GET.get("status")
        if status == "in_house":
            return queryset.in_house()
        if status in AdmissionStatus.values:
            return queryset.filter(status=status)
        return queryset


class AdmissionListView(DashboardPermissionMixin, TemplateView):
    template_name = "ipd/list.html"
    permission_required = VIEW_PERM
    page_title = _("Inpatients")
    active_menu = "admissions"

    def get_context_data(self, **kwargs):
        return {
            **super().get_context_data(**kwargs),
            "statuses": AdmissionStatus.choices,
            "can_add": self.request.user.has_perm("ipd.add_admission"),
        }


class AdmitView(DashboardPermissionMixin, View):
    template_name = "ipd/admit.html"
    permission_required = "ipd.add_admission"

    def respond(self, request, form, note, visit=None):
        return render(
            request,
            self.template_name,
            {
                "form": form,
                "note": note,
                "visit": visit,
                "active_menu": "admit",
                "page_title": _("Admit a patient"),
                "breadcrumbs": [
                    {"label": _("Inpatients"), "url": reverse("ipd:list")},
                    {"label": _("Admit")},
                ],
            },
        )

    def _note(self, request, data):
        """The consultation this came from, when it came from one."""
        key = data.get("consultation") or ""
        if not key.isdigit():
            return None
        return Consultation.objects.alive().select_related("doctor__user", "patient").filter(pk=key).first()

    def _visit(self, data):
        """The emergency visit this came from, when it came from one."""
        key = data.get("emergency") or ""
        if not key.isdigit():
            return None
        return EmergencyVisit.objects.here().select_related("patient", "consultation").filter(pk=key).first()

    def get(self, request):
        visit = self._visit(request.GET)
        note = visit.consultation if visit else self._note(request, request.GET)
        initial = {"patient": request.GET.get("patient"), "bed": request.GET.get("bed")}
        if visit is not None:
            initial.update(
                patient=visit.patient_id,
                consultant=visit.doctor_id,
                source=AdmissionSource.EMERGENCY,
                reason=visit.complaint,
            )
        if note is not None:
            initial.update(
                patient=note.patient_id,
                consultant=note.doctor_id,
                department=note.department_id,
                source=AdmissionSource.EMERGENCY if note.kind == "emergency" else AdmissionSource.OPD,
                provisional_diagnosis=note.summary_line[:250],
                reason=note.chief_complaint,
            )
        patient = Patient.objects.active().filter(pk=initial["patient"] or None).first()
        kin = patient.emergency_contact if patient else None
        if kin is not None:
            initial.update(
                guardian_name=kin.name, guardian_relation=kin.relationship, guardian_phone=kin.phone
            )
        form = AdmissionForm(initial=initial, tenant=request.tenant, branch=request.branch, user=request.user)
        return self.respond(request, form, note, visit)

    def post(self, request):
        visit = self._visit(request.POST)
        note = self._note(request, request.POST)
        form = AdmissionForm(request.POST, tenant=request.tenant, branch=request.branch, user=request.user)
        if not form.is_valid():
            return self.respond(request, form, note, visit)
        data = form.cleaned_data
        if note is not None and note.patient_id != data["patient"].pk:
            note = None
        try:
            # One transaction: never in a bed and still on the emergency board.
            with transaction.atomic():
                admission = services.admit(
                    tenant=request.tenant, actor=request.user, consultation=note, **data
                )
                here = EmergencyVisit.objects.here().filter(patient=admission.patient).first()
                if here is not None:
                    leave_emergency(here, admission, actor=request.user)
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.respond(request, form, note, visit)
        messages.success(
            request,
            _("%(name)s admitted as %(number)s.")
            % {"name": admission.patient.full_name, "number": admission.number},
        )
        return redirect("ipd:detail", pk=admission.pk)


# ------------------------------------------------------------- one patient's file

#: Each tab, what it is called, and what somebody needs to be shown it.
TABS = {
    "overview": (_("Overview"), VIEW_PERM),
    "notes": (_("Rounds & notes"), "ipd.view_nursingnote"),
    "medicines": (_("Medicines"), "ipd.view_medicationorder"),
    "charts": (_("Vitals & fluids"), "ipd.view_fluidentry"),
    "care": (_("Diet & consent"), "ipd.view_dietorder"),
    "bill": (_("Bill"), "ipd.view_ipdcharge"),
    "leaving": (_("Discharge"), VIEW_PERM),
}


def _day(request):
    try:
        return date.fromisoformat(request.GET.get("day") or "")
    except ValueError:
        return timezone.localdate()


def show_file(request, admission, tab, **bound):
    """Draw the file open at `tab`. `bound` holds a refused form, to give back as typed."""
    user = request.user
    if tab not in TABS:
        tab = "overview"
    if not user.has_perm(TABS[tab][1]):
        raise PermissionDenied("You cannot see this part of the file.")
    kwargs = {"tenant": request.tenant, "user": user}
    context = {
        "admission": admission,
        "patient": admission.patient,
        "allergies": list(admission.patient.allergies.all()),
        "stay": admission.current_stay,
        "tab": tab,
        "tabs": [(key, label) for key, (label, perm) in TABS.items() if user.has_perm(perm)],
        "death": DeathRecord.objects.filter(admission=admission).first(),
        "active_menu": "admissions",
        "page_title": admission.patient.full_name,
        "breadcrumbs": [
            {"label": _("Inpatients"), "url": reverse("ipd:list")},
            {"label": admission.number},
        ],
        **_TAB_CONTEXT[tab](request, admission, kwargs),
        **bound,
    }
    return render(request, "ipd/detail.html", context, status=400 if bound else 200)


def _overview(request, admission, kwargs):
    return {
        "transfer_form": TransferForm(admission=admission, **kwargs),
        "doctors": list(Doctor.objects.usable().select_related("user")),
        "diet": admission.diets.filter(ended_at__isnull=True).first(),
        "surgeries": (
            list(Surgery.objects.for_stay(admission).select_related("procedure", "surgeon__user", "theatre"))
            if request.user.has_perm("theatre.view_surgery")
            else []
        ),
        "handover": (
            admission.nursing_notes.filter(is_handover=True).select_related("written_by").first()
            if request.user.has_perm("ipd.view_nursingnote")
            else None
        ),
        "can_change": request.user.has_perm("ipd.change_admission"),
    }


def _notes(request, admission, kwargs):
    rounds = [
        {"when": r.seen_at, "round": r, "who": r.doctor.display_name}
        for r in admission.rounds.select_related("doctor__user")
    ]
    nursing = [
        {"when": n.written_at, "note": n, "who": n.written_by.full_name if n.written_by else ""}
        for n in admission.nursing_notes.select_related("written_by")
    ]
    return {
        "entries": sorted(rounds + nursing, key=lambda entry: entry["when"], reverse=True),
        "round_form": RoundForm(**kwargs),
        "note_form": NursingNoteForm(initial={"shift": ward.shift_at()}, **kwargs),
    }


def _medicines(request, admission, kwargs):
    day = _day(request)
    return {
        "day": day,
        "previous_day": day - timedelta(days=1),
        "next_day": day + timedelta(days=1),
        "is_today": day == timezone.localdate(),
        "chart": ward.medicine_chart(admission, day),
        "order_form": MedicineOrderForm(**kwargs),
        "not_given": [c for c in DoseStatus.choices if c[0] != DoseStatus.GIVEN],
        "can_order": request.user.has_perm("ipd.add_medicationorder"),
        "can_give": request.user.has_perm("ipd.add_medicationdose"),
    }


def _charts(request, admission, kwargs):
    readings = list(admission.vitals.select_related("taken_by").order_by("-taken_at")[:60])
    return {
        "readings": readings[:20],
        "vitals_rows": [
            {**v.as_row(), "taken_at": timezone.localtime(v.taken_at).strftime("%d %b %H:%M")}
            for v in reversed(readings)
        ],
        "vitals_form": VitalsForm(tenant=request.tenant),
        "fluid_form": FluidForm(**kwargs),
        "fluids": list(admission.fluids.select_related("recorded_by")[:60]),
        "balance": ward.fluid_balance(admission),
        "can_take_vitals": request.user.has_perm("emr.add_vitals"),
    }


def _care(request, admission, kwargs):
    return {
        "diets": list(admission.diets.select_related("ordered_by")),
        "diet_form": DietForm(**kwargs),
        "consents": list(admission.consents.all()),
        "consent_form": ConsentForm(**kwargs),
    }


def _bill(request, admission, kwargs):
    from apps.billing.cash import deposits_held
    from apps.billing.ledger import stay_bill

    user = request.user
    return {
        "money_bill": stay_bill(admission),
        "deposits_held": sum(row.left for row in deposits_held(admission.patient)),
        "charges": list(admission.charges.select_related("voided_by")),
        "total": billing.total(admission),
        "unposted_nights": _unposted_nights(admission),
        "unpriced": admission.charges.standing().filter(amount=0).count(),
        "charge_form": ChargeForm(**kwargs),
        "can_charge": user.has_perm("ipd.add_ipdcharge") and not admission.is_bill_closed,
        "can_void": user.has_perm("ipd.change_ipdcharge") and not admission.is_bill_closed,
        "can_finalise": user.has_perm("ipd.finalise_admission"),
        "can_clear": user.has_perm("ipd.clear_admission"),
    }


def _unposted_nights(admission):
    """Nights already over with no bed charge yet, which means the nightly job is not running."""
    if admission.is_bill_closed or not admission.is_in_house:
        return 0
    due = {f"bed:{day}" for day in billing.chargeable_days(admission, until=timezone.now())}
    return len(due - set(admission.charges.values_list("source_key", flat=True)))


def _leaving(request, admission, kwargs):
    user = request.user
    return {
        "summary": DischargeSummary.objects.filter(admission=admission).first(),
        "discharge_form": DischargeForm(**kwargs),
        "needs_clearance": billing.needs_clearance(admission),
        "doctor": getattr(user, "doctor", None),
        "can_write": user.has_perm("ipd.change_dischargesummary"),
        "can_order": user.has_perm("ipd.discharge_admission"),
        "can_release": user.has_perm("ipd.release_admission"),
        "can_record_death": user.has_perm("ipd.add_deathrecord"),
    }


_TAB_CONTEXT = {
    "overview": _overview,
    "notes": _notes,
    "medicines": _medicines,
    "charts": _charts,
    "care": _care,
    "bill": _bill,
    "leaving": _leaving,
}


class AdmissionDetailView(DashboardPermissionMixin, View):
    permission_required = VIEW_PERM

    def get(self, request, pk):
        return show_file(request, _admission(pk), request.GET.get("tab") or "overview")


class FileActionView(DashboardPermissionMixin, View):
    """One thing done to one stay. Back to the same tab, however it went."""

    tab = "overview"
    done = ""
    form_class = None
    #: The name the tab's template knows the form by, so a refused one lands in place.
    form_name = ""

    def make_form(self, request, admission):
        return self.form_class(request.POST, tenant=request.tenant, user=request.user)

    def act(self, admission, request, data):
        raise NotImplementedError

    def post(self, request, pk, **kwargs):
        admission = _admission(pk)
        form = self.make_form(request, admission) if self.form_class else None
        if form is not None and not form.is_valid():
            return show_file(request, admission, self.tab, **{self.form_name: form})
        try:
            self.act(admission, request, form.cleaned_data if form is not None else request.POST)
        except ValidationError as exc:
            if form is not None:
                form.add_error(None, exc.messages)
                return show_file(request, admission, self.tab, **{self.form_name: form})
            _say(request, exc)
        else:
            if self.done:
                messages.success(request, self.done)
        return self.back(request, pk)

    def back(self, request, pk):
        # The medicine round charts doses from its own page and wants to return there.
        target = request.POST.get("next") or ""
        if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}):
            return redirect(target)
        return redirect(f"{reverse('ipd:detail', args=[pk])}?tab={self.tab}")


class TransferView(FileActionView):
    permission_required = "ipd.change_admission"
    form_class, form_name = TransferForm, "transfer_form"
    done = _("Moved. The old bed is marked for cleaning.")

    def make_form(self, request, admission):
        return TransferForm(request.POST, admission=admission, tenant=request.tenant, user=request.user)

    def act(self, admission, request, data):
        services.transfer(admission, actor=request.user, **data)


class ConsultantView(FileActionView):
    permission_required = "ipd.change_admission"
    done = _("Consultant changed.")

    def act(self, admission, request, data):
        key = data.get("consultant") or ""
        doctor = Doctor.objects.usable().filter(pk=key).first() if key.isdigit() else None
        if doctor is None:
            raise ValidationError(_("Choose a doctor."))
        services.change_consultant(admission, doctor=doctor, actor=request.user)


class CancelAdmissionView(FileActionView):
    permission_required = "ipd.change_admission"
    done = _("Admission cancelled.")

    def act(self, admission, request, data):
        services.cancel_admission(admission, reason=data.get("reason", ""), actor=request.user)


# ----------------------------------------------------------------- at the bedside


class RoundAddView(FileActionView):
    permission_required = "ipd.add_wardround"
    tab, form_class, form_name = "notes", RoundForm, "round_form"
    done = _("Round recorded.")

    def act(self, admission, request, data):
        ward.add_round(admission, actor=request.user, **data)


class NursingNoteAddView(FileActionView):
    permission_required = "ipd.add_nursingnote"
    tab, form_class, form_name = "notes", NursingNoteForm, "note_form"
    done = _("Note added.")

    def act(self, admission, request, data):
        ward.add_nursing_note(admission, actor=request.user, **data)


class VitalsAddView(FileActionView):
    permission_required = "emr.add_vitals"
    tab, form_class, form_name = "charts", VitalsForm, "vitals_form"
    done = _("Readings saved.")

    def make_form(self, request, admission):
        return VitalsForm(request.POST, tenant=request.tenant)

    def act(self, admission, request, data):
        ward.add_vitals(admission, actor=request.user, **data)


class FluidAddView(FileActionView):
    permission_required = "ipd.add_fluidentry"
    tab, form_class, form_name = "charts", FluidForm, "fluid_form"
    done = _("Recorded.")

    def act(self, admission, request, data):
        ward.add_fluid(admission, actor=request.user, **data)


class FluidStrikeView(FileActionView):
    permission_required = "ipd.add_fluidentry"
    tab = "charts"
    done = _("Struck out.")

    def act(self, admission, request, data):
        entry = get_object_or_404(FluidEntry.objects.all(), pk=self.kwargs["entry_pk"], admission=admission)
        ward.strike(entry, reason=data.get("reason", ""), actor=request.user)


class MedicineOrderView(FileActionView):
    permission_required = "ipd.add_medicationorder"
    tab, form_class, form_name = "medicines", MedicineOrderForm, "order_form"
    done = _("Added to the chart.")

    def act(self, admission, request, data):
        ward.order_medicine(admission, actor=request.user, **data)


def _order(admission, pk):
    return get_object_or_404(MedicationOrder.objects.select_related("admission"), pk=pk, admission=admission)


class MedicineStopView(FileActionView):
    permission_required = "ipd.change_medicationorder"
    tab = "medicines"
    done = _("Stopped.")

    def act(self, admission, request, data):
        order = _order(admission, self.kwargs["order_pk"])
        ward.stop_medicine(order, reason=data.get("reason", ""), actor=request.user)


class DoseRecordView(FileActionView):
    permission_required = "ipd.add_medicationdose"
    tab = "medicines"
    done = _("Charted.")

    def act(self, admission, request, data):
        due_at = None
        if data.get("due_at"):
            try:
                due_at = datetime.fromisoformat(data["due_at"])
            except ValueError as exc:
                raise ValidationError(_("That dose is not on the chart.")) from exc
            if timezone.is_naive(due_at):
                raise ValidationError(_("That dose is not on the chart."))
        ward.record_dose(
            _order(admission, self.kwargs["order_pk"]),
            status=data.get("status", ""),
            due_at=due_at,
            reason=data.get("reason", ""),
            actor=request.user,
        )


class DoseStrikeView(FileActionView):
    permission_required = "ipd.add_medicationdose"
    tab = "medicines"
    done = _("Struck out. The dose is open again.")

    def act(self, admission, request, data):
        dose = get_object_or_404(
            MedicationDose.objects.all(), pk=self.kwargs["dose_pk"], order__admission=admission
        )
        ward.strike(dose, reason=data.get("reason", ""), actor=request.user)


class MedicineRoundView(DashboardPermissionMixin, TemplateView):
    """Everything due now, across the ward, in the order to do it."""

    template_name = "ipd/medicine_round.html"
    permission_required = "ipd.view_medicationorder"
    page_title = _("Medicine round")
    active_menu = "medicine_round"

    def get_context_data(self, **kwargs):
        key = self.request.GET.get("ward") or ""
        chosen = Ward.objects.filter(pk=key).first() if key.isdigit() else None
        wards = Ward.objects.active()
        if self.request.branch is not None:
            wards = wards.filter(floor__block__branch=self.request.branch)
        return {
            **super().get_context_data(**kwargs),
            "doses": ward.doses_due(branch=self.request.branch, ward=chosen),
            "ward_choices": list(wards.order_by("name")),
            "chosen_ward": chosen,
            "not_given": [c for c in DoseStatus.choices if c[0] != DoseStatus.GIVEN],
            "can_give": self.request.user.has_perm("ipd.add_medicationdose"),
        }


# -------------------------------------------------------------- diet and consent


class DietAddView(FileActionView):
    permission_required = "ipd.add_dietorder"
    tab, form_class, form_name = "care", DietForm, "diet_form"
    done = _("Diet changed.")

    def act(self, admission, request, data):
        ward.order_diet(admission, actor=request.user, **data)


class ConsentAddView(FileActionView):
    permission_required = "ipd.add_consentform"
    tab, form_class, form_name = "care", ConsentForm, "consent_form"
    done = _("Ready to print and sign.")

    def act(self, admission, request, data):
        ward.prepare_consent(admission, title=data["title"], body=data["body"], actor=request.user)


def _consent(pk, consent_pk):
    return get_object_or_404(
        models.ConsentForm.objects.select_related("admission__patient"), pk=consent_pk, admission_id=pk
    )


class ConsentAnswerView(FileActionView):
    permission_required = "ipd.change_consentform"
    tab = "care"
    done = _("Recorded.")

    def act(self, admission, request, data):
        ward.answer_consent(
            _consent(admission.pk, self.kwargs["consent_pk"]),
            signed_by_name=data.get("signed_by_name", ""),
            signed_by_relation=data.get("signed_by_relation", ""),
            witness_name=data.get("witness_name", ""),
            is_refused="refused" in data,
            scan=request.FILES.get("scan"),
            actor=request.user,
        )


class ConsentScanView(DashboardPermissionMixin, View):
    """The signed paper, behind the same permission as the rest of the file."""

    permission_required = "ipd.view_consentform"

    def get(self, request, pk, consent_pk):
        consent = _consent(pk, consent_pk)
        if not consent.scan:
            raise Http404("No copy was attached.")
        response = FileResponse(consent.scan.open("rb"))
        response["X-Content-Type-Options"] = "nosniff"
        return response


# ----------------------------------------------------------------------- the bill


class ChargeAddView(FileActionView):
    permission_required = "ipd.add_ipdcharge"
    tab, form_class, form_name = "bill", ChargeForm, "charge_form"
    done = _("Charge added.")

    def act(self, admission, request, data):
        billing.add_charge(admission, actor=request.user, **data)


class ChargeVoidView(FileActionView):
    permission_required = "ipd.change_ipdcharge"
    tab = "bill"
    done = _("Struck out.")

    def act(self, admission, request, data):
        charge = get_object_or_404(IpdCharge.objects.all(), pk=self.kwargs["charge_pk"], admission=admission)
        billing.void_charge(charge, reason=data.get("reason", ""), actor=request.user)


class ChargePostView(FileActionView):
    permission_required = "ipd.add_ipdcharge"
    tab = "bill"

    def act(self, admission, request, data):
        made = billing.post_charges(admission, actor=request.user)
        messages.success(
            request,
            (
                ngettext("%(n)s charge added.", "%(n)s charges added.", made) % {"n": made}
                if made
                else _("Nothing was missing.")
            ),
        )


class BillFinaliseView(FileActionView):
    permission_required = "ipd.finalise_admission"
    tab = "bill"
    done = _("The bill is closed.")

    def act(self, admission, request, data):
        billing.finalise_bill(admission, actor=request.user)


class BillReopenView(FileActionView):
    permission_required = "ipd.finalise_admission"
    tab = "bill"
    done = _("The bill is open again.")

    def act(self, admission, request, data):
        billing.reopen_bill(admission, actor=request.user)


class BillClearView(FileActionView):
    permission_required = "ipd.clear_admission"
    tab = "bill"
    done = _("Cleared. They can be given a gate pass.")

    def act(self, admission, request, data):
        billing.clear_bill(admission, note=data.get("note", ""), actor=request.user)


# ------------------------------------------------------------------------ leaving


class SummaryEditView(DashboardPermissionMixin, View):
    """The discharge summary builder. Opens on a draft put together from the record."""

    template_name = "ipd/summary_form.html"
    permission_required = "ipd.change_dischargesummary"
    LINE = ("written_as", "dose", "frequency", "duration", "instructions")

    def respond(self, request, admission, form, medicines, *, is_new=False):
        return render(
            request,
            self.template_name,
            {
                "admission": admission,
                "patient": admission.patient,
                "form": form,
                "medicines": medicines,
                "is_new": is_new,
                "frequencies": [value for value, _label in COMMON_FREQUENCIES],
                "can_sign": getattr(request.user, "doctor", None) is not None,
                "active_menu": "admissions",
                "page_title": _("Discharge summary"),
                "breadcrumbs": [
                    {"label": _("Inpatients"), "url": reverse("ipd:list")},
                    {"label": admission.number, "url": admission.get_absolute_url()},
                    {"label": _("Discharge summary")},
                ],
            },
        )

    def get(self, request, pk):
        admission = _admission(pk)
        summary = DischargeSummary.objects.filter(admission=admission).first()
        if summary is not None and summary.is_signed:
            return redirect("ipd:summary_print", pk=pk)
        if not admission.is_in_house:
            messages.error(request, _("They are no longer in the hospital."))
            return redirect("ipd:detail", pk=pk)
        if summary is not None:
            form = SummaryForm(instance=summary, tenant=request.tenant)
            return self.respond(request, admission, form, list(summary.medicines.all()))
        form = SummaryForm(initial=leaving.draft_from_record(admission), tenant=request.tenant)
        running = [
            {
                "written_as": order.written_as,
                "dose": order.dose,
                "instructions": order.instructions,
            }
            for order in admission.medication_orders.running().filter(kind="regular", route="oral")
        ]
        return self.respond(request, admission, form, running, is_new=True)

    def _lines(self, request):
        columns = [request.POST.getlist(f"med_{name}") for name in self.LINE]
        if len({len(values) for values in columns}) > 1:
            raise ValidationError(_("Some rows arrived incomplete, so nothing was saved. Try again."))
        return [dict(zip(self.LINE, row, strict=True)) for row in zip(*columns, strict=True)]

    def post(self, request, pk):
        admission = _admission(pk)
        form = SummaryForm(request.POST, tenant=request.tenant)
        try:
            lines = self._lines(request)
        except ValidationError as exc:
            _say(request, exc)
            return self.respond(request, admission, form, [])
        if not form.is_valid():
            return self.respond(request, admission, form, lines)
        try:
            leaving.save_summary(admission, medicines=lines, actor=request.user, **form.cleaned_data)
            if "sign" in request.POST:
                leaving.sign_summary(
                    admission, doctor=getattr(request.user, "doctor", None), actor=request.user
                )
        except ValidationError as exc:
            form.add_error(None, exc.messages)
            return self.respond(request, admission, form, lines)
        messages.success(request, _("Summary signed.") if "sign" in request.POST else _("Draft saved."))
        return redirect(f"{admission.get_absolute_url()}?tab=leaving")


class SummaryReopenView(FileActionView):
    permission_required = "ipd.change_dischargesummary"
    tab = "leaving"
    done = _("The summary can be changed again.")

    def act(self, admission, request, data):
        leaving.unsign_summary(admission, actor=request.user)


class DischargeOrderView(FileActionView):
    permission_required = "ipd.discharge_admission"
    tab, form_class, form_name = "leaving", DischargeForm, "discharge_form"
    done = _("Discharge ordered. Billing can close the bill now.")

    def act(self, admission, request, data):
        leaving.order_discharge(admission, actor=request.user, **data)


class DischargeTakeBackView(FileActionView):
    permission_required = "ipd.discharge_admission"
    tab = "leaving"
    done = _("They are staying.")

    def act(self, admission, request, data):
        leaving.take_back_discharge(admission, actor=request.user)


class ReleaseView(FileActionView):
    permission_required = "ipd.release_admission"
    tab = "leaving"
    done = _("They have left, and the bed is waiting to be cleaned.")

    def act(self, admission, request, data):
        leaving.release_patient(admission, actor=request.user)


class DeathAddView(DashboardPermissionMixin, View):
    template_name = "ipd/death_form.html"
    permission_required = "ipd.add_deathrecord"

    def respond(self, request, admission, form):
        return render(
            request,
            self.template_name,
            {
                "admission": admission,
                "form": form,
                "active_menu": "admissions",
                "page_title": _("Record a death"),
                "breadcrumbs": [
                    {"label": _("Inpatients"), "url": reverse("ipd:list")},
                    {"label": admission.number, "url": admission.get_absolute_url()},
                    {"label": _("Death record")},
                ],
            },
        )

    def get(self, request, pk):
        admission = _admission(pk)
        return self.respond(request, admission, DeathForm(tenant=request.tenant, user=request.user))

    def post(self, request, pk):
        admission = _admission(pk)
        form = DeathForm(request.POST, tenant=request.tenant, user=request.user)
        if not form.is_valid():
            return self.respond(request, admission, form)
        try:
            record = leaving.record_death(
                patient=admission.patient, admission=admission, actor=request.user, **form.cleaned_data
            )
        except ValidationError as exc:
            form.add_error(None, exc.messages)
            return self.respond(request, admission, form)
        messages.success(request, _("Recorded as %(number)s.") % {"number": record.number})
        return redirect(f"{admission.get_absolute_url()}?tab=leaving")


class DeathTable(ServerSideDataTableView):
    model = DeathRecord
    permission_required = "ipd.view_deathrecord"
    export_filename = "death-register"
    default_order = ("-died_at",)
    columns = [
        DataTableColumn("number", title="No."),
        DataTableColumn("died_at", title="Died"),
        DataTableColumn("patient", field="patient__full_name", title="Name"),
        DataTableColumn("mrn", field="patient__mrn", title="MRN"),
        DataTableColumn("immediate_cause", title="Cause"),
        DataTableColumn("signer_name", title="Certified by"),
        DataTableColumn("handed_to", title="Body handed to"),
        DataTableColumn(
            "actions",
            searchable=False,
            orderable=False,
            title="",
            render=lambda o, v: reverse("ipd:death_detail", kwargs={"pk": o.pk}),
        ),
    ]

    def get_base_queryset(self):
        return DeathRecord.objects.select_related("patient")


class DeathRegisterView(DashboardPermissionMixin, TemplateView):
    template_name = "ipd/death_register.html"
    permission_required = "ipd.view_deathrecord"
    page_title = _("Death register")
    active_menu = "death_register"


class DeathDetailView(DashboardPermissionMixin, View):
    permission_required = "ipd.view_deathrecord"

    def record(self, pk):
        return get_object_or_404(
            DeathRecord.objects.select_related("patient", "admission", "certified_by__user"), pk=pk
        )

    def get(self, request, pk):
        record = self.record(pk)
        return render(
            request,
            "ipd/death_detail.html",
            {
                "record": record,
                "can_change": request.user.has_perm("ipd.change_deathrecord"),
                "active_menu": "death_register",
                "page_title": record.patient.full_name,
                "breadcrumbs": [
                    {"label": _("Death register"), "url": reverse("ipd:death_register")},
                    {"label": record.number},
                ],
            },
        )

    def post(self, request, pk):
        if not request.user.has_perm("ipd.change_deathrecord"):
            raise PermissionDenied("You cannot change the death register.")
        try:
            leaving.hand_over_body(
                self.record(pk),
                handed_to=request.POST.get("handed_to", ""),
                relation=request.POST.get("relation", ""),
                nid=request.POST.get("nid", ""),
                actor=request.user,
            )
        except ValidationError as exc:
            _say(request, exc)
        else:
            messages.success(request, _("Recorded."))
        return redirect("ipd:death_detail", pk=pk)


# ------------------------------------------------------------------------- paper


class PrintView(DashboardPermissionMixin, TemplateView):
    """A sheet about one stay. Subclasses say which, and refuse if it is not ready."""

    permission_required = VIEW_PERM

    def extra(self, admission):
        return {}

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        admission = _admission(self.kwargs["pk"])
        context.update(
            {
                "admission": admission,
                "patient": admission.patient,
                "page_title": admission.number,
                **self.extra(admission),
            }
        )
        return context


class SummaryPrintView(PrintView):
    template_name = "ipd/print/summary.html"
    permission_required = "ipd.view_dischargesummary"

    def extra(self, admission):
        summary = DischargeSummary.objects.filter(admission=admission).first()
        if summary is None:
            raise Http404("No discharge summary has been written.")
        return {"summary": summary, "medicines": list(summary.medicines.all())}


class BillPrintView(PrintView):
    """The running bill while they are here; the final one once it is closed."""

    template_name = "ipd/print/bill.html"
    permission_required = "ipd.view_ipdcharge"

    def extra(self, admission):
        return {"groups": billing.summary(admission), "total": billing.total(admission)}


class GatePassPrintView(PrintView):
    template_name = "ipd/print/gate_pass.html"

    def extra(self, admission):
        if not admission.gate_pass_number:
            raise Http404("No gate pass has been issued.")
        return {"is_death": admission.outcome == Outcome.DIED}


class ConsentPrintView(PrintView):
    template_name = "ipd/print/consent.html"
    permission_required = "ipd.view_consentform"

    def extra(self, admission):
        return {"consent": _consent(admission.pk, self.kwargs["consent_pk"])}


class DeathPrintView(DashboardPermissionMixin, TemplateView):
    template_name = "ipd/print/death_certificate.html"
    permission_required = "ipd.view_deathrecord"

    def get_context_data(self, **kwargs):
        record = get_object_or_404(
            DeathRecord.objects.select_related("patient", "admission"), pk=self.kwargs["pk"]
        )
        return {
            **super().get_context_data(**kwargs),
            "record": record,
            "patient": record.patient,
            "page_title": record.number,
        }
