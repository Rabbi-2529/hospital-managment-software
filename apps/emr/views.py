"""The consultation console, the prescription builder and what prints."""

import json

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View

from apps.appointments.models import Appointment, AppointmentStatus
from apps.audit import capture
from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardPermissionMixin
from apps.masters.models import Diagnosis, Medicine
from apps.patients.models import Patient
from apps.staff.models import Doctor

from . import services
from .forms import (
    AttachmentForm,
    CertificateForm,
    ConsultationForm,
    StartConsultationForm,
    VitalsForm,
)
from .models import (
    COMMON_FREQUENCIES,
    Certificate,
    ClinicalNoteTemplate,
    Consultation,
    ConsultationStatus,
    DiagnosisCertainty,
    FavouriteMedicine,
    Prescription,
    PrescriptionTemplate,
    Route,
    Vitals,
)

# --------------------------------------------------------------------- lists


class ConsultationTable(ServerSideDataTableView):
    model = Consultation
    permission_required = "emr.view_consultation"
    export_filename = "consultations"
    default_order = ("-seen_at",)
    columns = [
        DataTableColumn("seen_at", title="When"),
        DataTableColumn("number", title="No."),
        DataTableColumn("patient", field="patient__full_name", title="Patient"),
        DataTableColumn("mrn", field="patient__mrn", title="MRN"),
        DataTableColumn("doctor", field="doctor__user__full_name", title="Doctor"),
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
            render=lambda o, v: reverse("emr:detail", kwargs={"pk": o.pk}),
        ),
    ]

    def get_base_queryset(self):
        queryset = Consultation.objects.alive().select_related("patient", "doctor__user")
        params = self.request.GET
        if params.get("doctor"):
            queryset = queryset.filter(doctor_id=params["doctor"])
        if params.get("status"):
            queryset = queryset.filter(status=params["status"])
        if params.get("mine") and getattr(self.request.user, "doctor", None):
            queryset = queryset.filter(doctor=self.request.user.doctor)
        return queryset


class ConsultationListView(DashboardPermissionMixin, TemplateView):
    template_name = "emr/list.html"
    permission_required = "emr.view_consultation"
    page_title = _("Consultations")
    active_menu = "consultations"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            {
                "doctors": list(Doctor.objects.alive().select_related("user")),
                "statuses": ConsultationStatus.choices,
                "drafts": Consultation.objects.alive().drafts().count(),
                "can_add": self.request.user.has_perm("emr.add_consultation"),
            }
        )
        return context


class MyClinicView(DashboardPermissionMixin, TemplateView):
    """The doctor's own screen: who is waiting, and the notes still open.

    A draft note is the thing most likely to be forgotten, so it goes at the top
    rather than in a list the doctor would have to go looking for.
    """

    template_name = "emr/clinic.html"
    permission_required = "emr.add_consultation"
    page_title = _("My clinic")
    active_menu = "clinic"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        doctor = getattr(self.request.user, "doctor", None)
        today = timezone.localdate()
        waiting = []
        if doctor is not None:
            waiting = list(
                Appointment.objects.filter(
                    doctor=doctor,
                    start_at__date=today,
                    status__in=(
                        AppointmentStatus.CHECKED_IN,
                        AppointmentStatus.CALLED,
                        AppointmentStatus.IN_CONSULTATION,
                    ),
                )
                .select_related("patient")
                .order_by("token_no", "start_at")
            )
        context.update(
            {
                "doctor": doctor,
                "waiting": waiting,
                "drafts": list(
                    Consultation.objects.alive()
                    .drafts()
                    .filter(**({"doctor": doctor} if doctor else {}))
                    .select_related("patient")[:10]
                ),
                "seen_today": Consultation.objects.alive()
                .signed()
                .filter(seen_at__date=today, **({"doctor": doctor} if doctor else {}))
                .count(),
                "start_form": StartConsultationForm(
                    tenant=self.request.tenant,
                    initial={"doctor": doctor.pk if doctor else None},
                ),
            }
        )
        return context


# ---------------------------------------------------------------- the note


class StartView(DashboardPermissionMixin, View):
    """Open a note, from an appointment or for a walk-in."""

    permission_required = "emr.add_consultation"

    def post(self, request):
        appointment = None
        if request.POST.get("appointment"):
            appointment = get_object_or_404(Appointment.objects.all(), pk=request.POST["appointment"])
            patient, doctor = appointment.patient, appointment.doctor
            branch, department = appointment.branch, appointment.department
            kind = "opd"
        else:
            form = StartConsultationForm(request.POST, tenant=request.tenant)
            if not form.is_valid():
                for field, errors in form.errors.items():
                    messages.error(request, f"{field}: {errors[0]}")
                return redirect("emr:clinic")
            patient = form.cleaned_data["patient"]
            doctor = form.cleaned_data["doctor"]
            department = form.cleaned_data["department"]
            branch = request.branch or doctor.branch_of_record()
            kind = form.cleaned_data["kind"]

        try:
            consultation = services.start_consultation(
                tenant=request.tenant,
                patient=patient,
                doctor=doctor,
                branch=branch,
                department=department,
                kind=kind,
                appointment=appointment,
                actor=request.user,
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("emr:clinic")
        return redirect("emr:edit", pk=consultation.pk)


class ConsultationEditView(DashboardPermissionMixin, View):
    """The console. One long form, because a doctor has a patient in front of them."""

    template_name = "emr/edit.html"
    permission_required = "emr.change_consultation"
    active_menu = "clinic"

    def get_object(self):
        return get_object_or_404(
            Consultation.objects.alive().select_related("patient", "doctor__user", "branch"),
            pk=self.kwargs["pk"],
        )

    def context(self, consultation, form=None):
        patient = consultation.patient
        recent = list(Vitals.objects.filter(patient=patient).order_by("-taken_at")[:12])
        prescription = Prescription.objects.filter(consultation=consultation).first()
        items = list(prescription.items.select_related("medicine")) if prescription else []
        # A frequency outside the common list still needs an option to sit in, or
        # reopening the note and saving it would silently blank the direction.
        common = {value for value, _label in COMMON_FREQUENCIES}
        unusual = sorted({item.frequency for item in items if item.frequency} - common)
        return {
            "consultation": consultation,
            "patient": patient,
            "form": form or ConsultationForm(instance=consultation, tenant=consultation.tenant),
            "vitals_form": VitalsForm(tenant=consultation.tenant),
            "latest_vitals": recent[0] if recent else None,
            "vitals_history": list(reversed([v.as_row() for v in recent])),
            "diagnoses": list(consultation.diagnoses.select_related("coded")),
            "certainties": DiagnosisCertainty.choices,
            "prescription": prescription,
            "items": items,
            "investigations": list(
                consultation.investigations.select_related("lab_test", "imaging_procedure")
            ),
            "attachments": list(consultation.attachments.all()),
            "attachment_form": AttachmentForm(tenant=consultation.tenant),
            "frequencies": [*COMMON_FREQUENCIES, *((value, value) for value in unusual)],
            "routes": Route.choices,
            "favourites": list(
                FavouriteMedicine.objects.filter(doctor=consultation.doctor).select_related("medicine")[:12]
            ),
            "templates": list(PrescriptionTemplate.objects.active().filter(doctor=consultation.doctor)),
            "note_templates": list(ClinicalNoteTemplate.objects.active()),
            "allergies": list(patient.allergies.all()) if hasattr(patient, "allergies") else [],
            "history": list(
                Consultation.objects.alive()
                .signed()
                .filter(patient=patient)
                .exclude(pk=consultation.pk)
                .select_related("doctor__user")[:8]
            ),
            "page_title": patient.full_name,
            "active_menu": self.active_menu,
            "breadcrumbs": [
                {"label": _("Consultations"), "url": reverse("emr:list")},
                {"label": patient.full_name},
            ],
        }

    def get(self, request, pk):
        consultation = self.get_object()
        if not consultation.is_editable:
            return redirect("emr:detail", pk=pk)
        return render(request, self.template_name, self.context(consultation))

    def post(self, request, pk):
        consultation = self.get_object()
        form = ConsultationForm(request.POST, instance=consultation, tenant=consultation.tenant)
        if not form.is_valid():
            return render(request, self.template_name, self.context(consultation, form))

        try:
            # All of it or none of it: a note saved without its prescription looks
            # finished to whoever opens it next.
            with transaction.atomic():
                form.save()
                services.set_diagnoses(consultation, self._diagnoses(request), actor=request.user)
                services.save_prescription(
                    consultation,
                    self._lines(request),
                    actor=request.user,
                    note=request.POST.get("pharmacy_note", ""),
                )
                services.set_investigations(consultation, self._investigations(request), actor=request.user)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return render(request, self.template_name, self.context(consultation, form))

        if request.POST.get("action") == "sign":
            try:
                services.sign(consultation, actor=request.user)
            except ValidationError as exc:
                messages.error(request, " ".join(exc.messages))
                return redirect("emr:edit", pk=pk)
            messages.success(request, _("Note signed."))
            return redirect("emr:detail", pk=pk)

        messages.success(request, _("Saved."))
        return redirect("emr:edit", pk=pk)

    # The three repeating sections arrive as parallel lists, which is what a plain
    # HTML form of cloned rows posts. Zipping them here keeps the page free of
    # formset management-form machinery that the clone button would have to update.
    @staticmethod
    def _rows(request, prefix, names):
        """The repeated fields of one section, one dict per row on the page.

        The lists must be the same length. An empty `<select>` posts nothing at
        all, which shifts every later value up a row -- and here that means one
        medicine printed with another one's dose. The page gives each select a
        blank option so it always posts; if that ever stops being true, refuse
        the save rather than guess which dose belongs to what.
        """
        columns = {name: request.POST.getlist(f"{prefix}_{name}") for name in names}
        if len({len(values) for values in columns.values()}) > 1:
            raise ValidationError(_("Some rows arrived incomplete, so nothing was saved. Try again."))
        return [dict(zip(names, row, strict=True)) for row in zip(*columns.values(), strict=True)]

    @staticmethod
    def _by_pk(queryset, rows, name):
        wanted = [row[name] for row in rows if row[name].isdigit()]
        return {str(obj.pk): obj for obj in queryset.filter(pk__in=wanted)}

    def _diagnoses(self, request):
        rows = self._rows(request, "diagnosis", ("coded", "text", "certainty"))
        catalogue = self._by_pk(Diagnosis.objects, rows, "coded")
        primary = request.POST.get("diagnosis_primary")
        return [
            {
                "coded": catalogue.get(row["coded"]),
                "text": row["text"],
                "certainty": (
                    row["certainty"]
                    if row["certainty"] in DiagnosisCertainty.values
                    else DiagnosisCertainty.PROVISIONAL
                ),
                "is_primary": str(index) == primary,
            }
            for index, row in enumerate(rows)
        ]

    def _lines(self, request):
        rows = self._rows(
            request,
            "rx",
            ("medicine", "written_as", "dose", "frequency", "duration", "route", "instructions"),
        )
        catalogue = self._by_pk(Medicine.objects, rows, "medicine")
        lines = []
        for row in rows:
            medicine = catalogue.get(row["medicine"])
            row["medicine"] = medicine
            # A chosen medicine names itself. Keeping a typed name beside it would
            # let a line that was switched to another drug print the old one.
            if medicine is not None:
                row["written_as"] = ""
            if row["route"] not in Route.values:
                row["route"] = Route.ORAL
            lines.append(row)
        return lines

    def _investigations(self, request):
        from apps.lab.models import LabTest, Urgency
        from apps.radiology.models import ImagingProcedure

        rows = self._rows(request, "inv", ("test", "text", "urgency"))
        # One box offers tests and scans together, so each value says which it is.
        for row in rows:
            kind, _sep, key = row["test"].partition(":")
            row["lab"] = key if kind == "lab" else ""
            row["img"] = key if kind == "img" else ""
        tests = self._by_pk(LabTest.objects, rows, "lab")
        scans = self._by_pk(ImagingProcedure.objects, rows, "img")
        return [
            {
                "lab_test": tests.get(row["lab"]),
                "imaging_procedure": scans.get(row["img"]),
                "text": "" if row["lab"] in tests or row["img"] in scans else row["text"],
                "urgency": row["urgency"] if row["urgency"] in Urgency.values else Urgency.ROUTINE,
            }
            for row in rows
        ]


class InvestigationOptionsView(DashboardPermissionMixin, View):
    """Tests and scans in one search, because the doctor is asking one question.

    Not a Select2 source of its own: those read one model each, and this is two
    departments' catalogues side by side.
    """

    permission_required = "emr.change_consultation"

    def get(self, request):
        from apps.lab.models import LabTest
        from apps.radiology.models import ImagingProcedure

        term = (request.GET.get("q") or "").strip()
        tests = (
            LabTest.objects.active()
            .filter(Q(name__icontains=term) | Q(code__icontains=term) | Q(short_name__icontains=term))
            .order_by("name")[:15]
        )
        scans = (
            ImagingProcedure.objects.active()
            .filter(Q(name__icontains=term) | Q(code__icontains=term) | Q(body_part__icontains=term))
            .order_by("name")[:15]
        )
        groups = [
            (_("Laboratory"), [{"id": f"lab:{t.pk}", "text": str(t)} for t in tests]),
            (_("Imaging"), [{"id": f"img:{p.pk}", "text": str(p)} for p in scans]),
        ]
        return JsonResponse(
            {"results": [{"text": str(label), "children": rows} for label, rows in groups if rows]}
        )


class ConsultationDetailView(DashboardPermissionMixin, TemplateView):
    """The signed note, read-only."""

    template_name = "emr/detail.html"
    permission_required = "emr.view_consultation"
    active_menu = "consultations"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        consultation = get_object_or_404(
            Consultation.objects.alive().select_related("patient", "doctor__user", "branch"),
            pk=self.kwargs["pk"],
        )
        capture.saw(self.request, consultation)
        context.update(
            {
                "consultation": consultation,
                "patient": consultation.patient,
                "diagnoses": list(consultation.diagnoses.select_related("coded")),
                "prescription": getattr(consultation, "prescription", None),
                "vitals": list(consultation.vitals.all()),
                "investigations": list(
                    consultation.investigations.select_related(
                        "lab_test", "lab_order", "imaging_procedure", "imaging_study"
                    )
                ),
                "certificates": list(consultation.certificates.all()),
                "attachments": list(consultation.attachments.all()),
                "lab_orders": list(consultation.lab_orders.all()),
                "imaging_studies": list(consultation.imaging_studies.select_related("procedure")),
                "certificate_form": CertificateForm(tenant=consultation.tenant),
                "can_change": self.request.user.has_perm("emr.change_consultation"),
                "can_order_lab": self.request.user.has_perm("lab.add_laborder")
                and consultation.investigations.filter(
                    lab_test__isnull=False, lab_order__isnull=True
                ).exists(),
                "can_order_imaging": self.request.user.has_perm("radiology.add_imagingstudy")
                and consultation.investigations.filter(
                    imaging_procedure__isnull=False, imaging_study__isnull=True
                ).exists(),
                "page_title": consultation.patient.full_name,
                "breadcrumbs": [
                    {"label": _("Consultations"), "url": reverse("emr:list")},
                    {"label": consultation.number or str(consultation.pk)},
                ],
            }
        )
        return context


class AmendView(DashboardPermissionMixin, View):
    permission_required = "emr.change_consultation"

    def post(self, request, pk):
        consultation = get_object_or_404(Consultation.objects.alive(), pk=pk)
        try:
            services.amend(consultation, reason=request.POST.get("reason", ""), actor=request.user)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("emr:detail", pk=pk)
        messages.success(request, _("Reopened for amendment."))
        return redirect("emr:edit", pk=pk)


class VitalsAddView(DashboardPermissionMixin, View):
    """Nurses record vitals; they have no business writing the clinical note."""

    permission_required = "emr.add_vitals"

    def post(self, request, pk=None):
        consultation = get_object_or_404(Consultation.objects.alive(), pk=pk) if pk else None
        patient = (
            consultation.patient
            if consultation
            else get_object_or_404(Patient.objects.active(), pk=request.POST.get("patient"))
        )
        form = VitalsForm(request.POST, tenant=request.tenant)
        if not form.is_valid():
            for errors in form.errors.values():
                messages.error(request, errors[0])
        else:
            services.record_vitals(
                consultation=consultation,
                patient=patient,
                tenant=request.tenant,
                actor=request.user,
                **form.cleaned_data,
            )
            messages.success(request, _("Vitals recorded."))
        return redirect(
            request.POST.get("next")
            or (reverse("emr:edit", kwargs={"pk": pk}) if pk else patient.get_absolute_url())
        )


class AttachmentAddView(DashboardPermissionMixin, View):
    permission_required = "emr.add_consultationattachment"

    def post(self, request, pk):
        consultation = get_object_or_404(Consultation.objects.alive(), pk=pk)
        form = AttachmentForm(request.POST, request.FILES, tenant=request.tenant)
        if form.is_valid():
            attachment = form.save(commit=False)
            attachment.tenant = request.tenant
            attachment.consultation = consultation
            attachment.uploaded_by = request.user
            attachment.save()
            messages.success(request, _("Attached."))
        else:
            messages.error(request, _("That file could not be attached."))
        return redirect("emr:edit", pk=pk)


# ------------------------------------------------------------- certificates


class CertificateAddView(DashboardPermissionMixin, View):
    permission_required = "emr.add_certificate"

    def post(self, request, pk):
        consultation = get_object_or_404(Consultation.objects.alive(), pk=pk)
        form = CertificateForm(request.POST, tenant=request.tenant)
        if not form.is_valid():
            for field, errors in form.errors.items():
                messages.error(request, f"{field}: {errors[0]}")
            return redirect("emr:detail", pk=pk)
        try:
            certificate = services.issue_certificate(
                consultation=consultation, actor=request.user, **form.cleaned_data
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("emr:detail", pk=pk)
        return redirect("emr:certificate_print", pk=certificate.pk)


class CertificatePrintView(DashboardPermissionMixin, TemplateView):
    template_name = "emr/print/certificate.html"
    permission_required = "emr.view_certificate"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["certificate"] = get_object_or_404(
            Certificate.objects.select_related("patient", "doctor__user"), pk=self.kwargs["pk"]
        )
        return context


def prescription_sheet(prescription):
    """What the printed sheet needs. The patient portal prints the same one."""
    consultation = prescription.consultation
    return {
        "prescription": prescription,
        "consultation": consultation,
        "items": list(prescription.items.all()),
        "diagnoses": list(consultation.diagnoses.select_related("coded")) if consultation else [],
        "vitals": consultation.vitals.first() if consultation else None,
        "investigations": list(consultation.investigations.all()) if consultation else [],
    }


class PrescriptionPrintView(DashboardPermissionMixin, TemplateView):
    """The sheet the patient leaves with, on the hospital's letterhead."""

    template_name = "emr/print/prescription.html"
    permission_required = "emr.view_prescription"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        prescription = get_object_or_404(
            Prescription.objects.select_related("patient", "doctor__user", "consultation"),
            pk=self.kwargs["pk"],
        )
        context.update(prescription_sheet(prescription))
        return context


class ConsultationPrintView(DashboardPermissionMixin, TemplateView):
    template_name = "emr/print/consultation.html"
    permission_required = "emr.view_consultation"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        consultation = get_object_or_404(
            Consultation.objects.alive().select_related("patient", "doctor__user"),
            pk=self.kwargs["pk"],
        )
        context.update(
            {
                "consultation": consultation,
                "diagnoses": list(consultation.diagnoses.select_related("coded")),
                "prescription": getattr(consultation, "prescription", None),
                "vitals": list(consultation.vitals.all()),
                "investigations": list(consultation.investigations.all()),
            }
        )
        return context


# ------------------------------------------------------------------- JSON


class FavouritesView(DashboardPermissionMixin, View):
    """What this doctor usually prescribes, for the builder's quick-add row."""

    permission_required = "emr.add_consultation"

    def get(self, request):
        doctor = getattr(request.user, "doctor", None)
        if doctor is None and request.GET.get("doctor"):
            doctor = Doctor.objects.filter(pk=request.GET["doctor"]).first()
        if doctor is None:
            return JsonResponse({"favourites": []})
        rows = (
            FavouriteMedicine.objects.filter(doctor=doctor)
            .select_related("medicine")
            .order_by("-times_used")[:15]
        )
        return JsonResponse(
            {
                "favourites": [
                    {
                        "id": f.medicine_id,
                        "label": f.medicine.label,
                        "generic": f.medicine.generic_name,
                        "dose": f.dose or f.medicine.default_dose,
                        "frequency": f.frequency or f.medicine.default_frequency,
                        "duration": f.duration or f.medicine.default_duration,
                        "instructions": f.instructions or f.medicine.default_instructions,
                        "used": f.times_used,
                    }
                    for f in rows
                ]
            }
        )


class TemplateApplyView(DashboardPermissionMixin, View):
    permission_required = "emr.add_consultation"

    def get(self, request, pk):
        template = get_object_or_404(PrescriptionTemplate.objects.active(), pk=pk)
        return JsonResponse({"lines": services.apply_template(template)})


class TemplateSaveView(DashboardPermissionMixin, View):
    """Save the lines currently on screen as "the usual for this"."""

    permission_required = "emr.add_prescriptiontemplate"

    def post(self, request, pk):
        consultation = get_object_or_404(Consultation.objects.alive(), pk=pk)
        name = (request.POST.get("name") or "").strip()
        if not name:
            return JsonResponse({"ok": False, "error": str(_("Give it a name."))}, status=400)
        try:
            lines = json.loads(request.POST.get("lines") or "[]")
        except ValueError:
            return JsonResponse({"ok": False, "error": str(_("Could not read the lines."))}, status=400)

        template, created = PrescriptionTemplate.objects.get_or_create(
            tenant=request.tenant,
            doctor=consultation.doctor,
            name=name[:120],
            defaults={"lines": lines},
        )
        if not created:
            template.lines = lines
            template.save(update_fields=["lines", "updated_at"])
        return JsonResponse({"ok": True, "id": template.pk, "name": template.name})


class NoteTemplateView(DashboardPermissionMixin, View):
    permission_required = "emr.add_consultation"

    def get(self, request):
        field = request.GET.get("field") or ""
        rows = ClinicalNoteTemplate.objects.active()
        if field:
            rows = rows.filter(field=field)
        return JsonResponse(
            {"templates": [{"id": t.pk, "name": t.name, "body": t.body, "field": t.field} for t in rows]}
        )


class VitalsTrendView(DashboardPermissionMixin, View):
    """The trend chart's data. A single reading says little; a year of them says a lot."""

    permission_required = "emr.view_vitals"

    def get(self, request, patient_pk):
        patient = get_object_or_404(Patient.objects.active(), pk=patient_pk)
        rows = list(Vitals.objects.filter(patient=patient).order_by("-taken_at")[:40])
        rows.reverse()
        return JsonResponse(
            {
                "labels": [timezone.localtime(v.taken_at).strftime("%d %b") for v in rows],
                "systolic": [v.systolic for v in rows],
                "diastolic": [v.diastolic for v in rows],
                "pulse": [v.pulse for v in rows],
                "weight": [float(v.weight_kg) if v.weight_kg else None for v in rows],
                "bmi": [float(v.bmi) if v.bmi else None for v in rows],
                "spo2": [v.spo2 for v in rows],
            }
        )


class OrderLabView(DashboardPermissionMixin, View):
    """Send this consultation's investigations to the laboratory."""

    permission_required = "lab.add_laborder"

    def post(self, request, pk):
        from apps.lab import services as lab_services

        consultation = get_object_or_404(Consultation.objects.alive(), pk=pk)
        pending = list(consultation.investigations.filter(lab_order__isnull=True))
        try:
            order = lab_services.order_from_investigations(consultation, pending, actor=request.user)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("emr:detail", pk=pk)
        messages.success(request, _("Sent to the laboratory as %(number)s.") % {"number": order.number})
        return redirect("lab:order_detail", pk=order.pk)


class OrderImagingView(DashboardPermissionMixin, View):
    """Send this consultation's scans to the imaging department."""

    permission_required = "radiology.add_imagingstudy"

    def post(self, request, pk):
        from apps.radiology import services as imaging

        consultation = get_object_or_404(Consultation.objects.alive(), pk=pk)
        pending = list(consultation.investigations.filter(imaging_study__isnull=True))
        try:
            studies = imaging.studies_from_investigations(consultation, pending, actor=request.user)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(
                request,
                _("Sent to imaging: %(numbers)s.") % {"numbers": ", ".join(s.number for s in studies)},
            )
        return redirect("emr:detail", pk=pk)


def patient_or_404(pk):
    patient = Patient.objects.filter(pk=pk).first()
    if patient is None:
        raise Http404("No such patient.")
    return patient
