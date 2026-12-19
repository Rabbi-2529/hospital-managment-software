"""Patient screens: register, find, read, merge, print a card."""

import io

from django.contrib import messages
from django.db.models import Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View

import qrcode
import qrcode.image.svg

from apps.audit import capture
from apps.core.crypto import digest
from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.events import announce
from apps.core.mixins import DashboardPermissionMixin

from . import services
from .forms import (
    AllergyForm,
    ConditionForm,
    DocumentForm,
    InsuranceForm,
    MergeForm,
    NextOfKinForm,
    PatientForm,
)
from .models import Patient
from .timeline import available_sources, build, group_by_day

# --------------------------------------------------------------------------- list


class PatientTable(ServerSideDataTableView):
    model = Patient
    permission_required = "patients.view_patient"
    export_filename = "patients"
    default_order = ("-registered_on", "-id")
    columns = [
        DataTableColumn("mrn", title="MRN"),
        DataTableColumn("full_name", title="Name"),
        DataTableColumn(
            "age", searchable=False, orderable=False, title="Age", render=lambda o, v: o.age_display
        ),
        DataTableColumn("gender", title="Gender", render=lambda o, v: o.get_gender_display()),
        DataTableColumn("phone", title="Phone"),
        DataTableColumn("branch", field="branch__name", title="Branch"),
        DataTableColumn("registered_on", title="Registered"),
        DataTableColumn(
            "flags",
            searchable=False,
            orderable=False,
            title="",
            render=lambda o, v: {
                "allergies": len(o.critical_allergies),
                "deceased": o.is_deceased,
            },
        ),
        DataTableColumn(
            "actions",
            searchable=False,
            orderable=False,
            title="",
            render=lambda o, v: reverse("patients:detail", kwargs={"pk": o.pk}),
        ),
    ]

    def exact_search(self, term):
        # The national ID is encrypted: the whole number finds the patient by its fingerprint.
        return Q(nid_digest=digest(term))

    def get_base_queryset(self):
        queryset = Patient.objects.active().select_related("branch").prefetch_related("allergies")
        branch = self.request.GET.get("branch")
        if branch:
            queryset = queryset.filter(branch_id=branch)
        if self.request.GET.get("deceased") == "1":
            queryset = queryset.filter(is_deceased=True)
        return queryset


class PatientListView(DashboardPermissionMixin, TemplateView):
    template_name = "patients/list.html"
    permission_required = "patients.view_patient"
    page_title = _("Patients")
    active_menu = "patients"

    def get_context_data(self, **kwargs):
        from apps.masters.models import Branch

        context = super().get_context_data(**kwargs)
        context["branches"] = list(Branch.objects.usable())
        context["can_add"] = self.request.user.has_perm("patients.add_patient")
        context["total"] = Patient.objects.active().count()
        return context


# ----------------------------------------------------------------- registration


class PatientCreateView(DashboardPermissionMixin, View):
    permission_required = "patients.add_patient"
    template_name = "patients/form.html"
    active_menu = "patient_add"

    def render_form(self, form, duplicates=()):
        return render(
            self.request,
            self.template_name,
            {
                "form": form,
                "duplicates": duplicates,
                "page_title": _("Register a patient"),
                "active_menu": self.active_menu,
                "breadcrumbs": [
                    {"label": _("Patients"), "url": reverse("patients:list")},
                    {"label": _("Register")},
                ],
            },
        )

    def get(self, request):
        return self.render_form(PatientForm(tenant=request.tenant, branch=request.branch, actor=request.user))

    def post(self, request):
        form = PatientForm(
            request.POST, request.FILES, tenant=request.tenant, branch=request.branch, actor=request.user
        )
        if not form.is_valid():
            return self.render_form(form)

        # Checked after validation so the warning uses cleaned values, and shown rather
        # than enforced: the person at the desk can see things the database cannot.
        if not request.POST.get("ignore_duplicates"):
            duplicates = services.find_duplicates(
                tenant=request.tenant,
                full_name=form.cleaned_data.get("full_name", ""),
                phone=form.cleaned_data.get("phone", ""),
                nid=form.cleaned_data.get("nid", ""),
                date_of_birth=form.cleaned_data.get("date_of_birth"),
            )
            if duplicates:
                return self.render_form(form, duplicates)

        patient = form.save(commit=False)
        services.assign_mrn(patient, branch=patient.branch)
        patient.save()
        announce("patient_registered", patient)
        messages.success(
            request, _("%(name)s registered as %(mrn)s.") % {"name": patient.full_name, "mrn": patient.mrn}
        )
        return redirect("patients:detail", pk=patient.pk)


class PatientUpdateView(DashboardPermissionMixin, View):
    permission_required = "patients.change_patient"
    template_name = "patients/form.html"
    active_menu = "patients"

    def get_patient(self):
        return get_object_or_404(Patient.objects.alive(), pk=self.kwargs["pk"])

    def render_form(self, form, patient):
        return render(
            self.request,
            self.template_name,
            {
                "form": form,
                "object": patient,
                "page_title": patient.full_name,
                "active_menu": self.active_menu,
                "breadcrumbs": [
                    {"label": _("Patients"), "url": reverse("patients:list")},
                    {"label": patient.mrn, "url": patient.get_absolute_url()},
                    {"label": _("Edit")},
                ],
            },
        )

    def get(self, request, pk):
        patient = self.get_patient()
        return self.render_form(
            PatientForm(instance=patient, tenant=request.tenant, branch=request.branch), patient
        )

    def post(self, request, pk):
        patient = self.get_patient()
        form = PatientForm(
            request.POST, request.FILES, instance=patient, tenant=request.tenant, branch=request.branch
        )
        if not form.is_valid():
            return self.render_form(form, patient)
        form.save()
        messages.success(request, _("Patient record updated."))
        return redirect("patients:detail", pk=patient.pk)


# --------------------------------------------------------------------- detail


class PatientDetailView(DashboardPermissionMixin, TemplateView):
    template_name = "patients/detail.html"
    permission_required = "patients.view_patient"
    active_menu = "patients"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        patient = get_object_or_404(
            Patient.objects.alive().select_related("branch", "merged_into"), pk=self.kwargs["pk"]
        )
        user = self.request.user
        capture.saw(self.request, patient)
        events, problems = build(patient, user)

        context.update(
            {
                "patient": patient,
                "timeline": group_by_day(events),
                "timeline_problems": problems,
                "timeline_sources": available_sources(user),
                "kin": list(patient.kin.all()),
                "allergies": list(patient.allergies.all()),
                "conditions": list(patient.conditions.all()),
                "policies": list(patient.policies.all()),
                "documents": list(patient.documents.all()),
                "kin_form": NextOfKinForm(tenant=self.request.tenant),
                "allergy_form": AllergyForm(tenant=self.request.tenant),
                "condition_form": ConditionForm(tenant=self.request.tenant),
                "insurance_form": InsuranceForm(tenant=self.request.tenant),
                "document_form": DocumentForm(tenant=self.request.tenant),
                "can_change": user.has_perm("patients.change_patient"),
                "can_merge": user.has_perm("patients.add_patientmerge"),
                "page_title": patient.full_name,
                "breadcrumbs": [
                    {"label": _("Patients"), "url": reverse("patients:list")},
                    {"label": patient.mrn},
                ],
            }
        )
        return context


class PatientSubFormView(DashboardPermissionMixin, View):
    """Adds one row to a patient's list of kin, allergies, conditions and so on.

    One view rather than five, because the only thing that differs is the form.
    """

    permission_required = "patients.change_patient"
    FORMS = {
        "kin": (NextOfKinForm, _("Next of kin added.")),
        "allergy": (AllergyForm, _("Allergy recorded.")),
        "condition": (ConditionForm, _("Condition recorded.")),
        "insurance": (InsuranceForm, _("Policy added.")),
        "document": (DocumentForm, _("Document uploaded.")),
    }

    def post(self, request, pk, kind):
        patient = get_object_or_404(Patient.objects.alive(), pk=pk)
        entry = self.FORMS.get(kind)
        if entry is None:
            raise Http404("No such patient sub-form.")
        form_class, success = entry
        form = form_class(request.POST, request.FILES, tenant=request.tenant)
        if form.is_valid():
            row = form.save(commit=False)
            row.tenant = request.tenant
            row.patient = patient
            for field in ("noted_by", "uploaded_by"):
                if hasattr(row, field) and getattr(row, f"{field}_id") is None:
                    setattr(row, field, request.user)
            row.save()
            messages.success(request, success)
        else:
            for field, errors in form.errors.items():
                messages.error(request, f"{field}: {errors[0]}")
        return redirect("patients:detail", pk=pk)


class PatientSubDeleteView(DashboardPermissionMixin, View):
    permission_required = "patients.change_patient"
    RELATIONS = {
        "kin": "kin",
        "allergy": "allergies",
        "condition": "conditions",
        "insurance": "policies",
        "document": "documents",
    }

    def post(self, request, pk, kind, row_pk):
        patient = get_object_or_404(Patient.objects.alive(), pk=pk)
        relation = self.RELATIONS.get(kind)
        if relation is None:
            raise Http404("No such patient sub-form.")
        get_object_or_404(getattr(patient, relation), pk=row_pk).delete()
        messages.success(request, _("Removed."))
        return redirect("patients:detail", pk=pk)


# ------------------------------------------------------------ duplicates & merge


class DuplicateCheckView(DashboardPermissionMixin, View):
    """Live duplicate lookup while someone types into the registration form."""

    permission_required = "patients.view_patient"

    def get(self, request):
        matches = services.find_duplicates(
            tenant=request.tenant,
            full_name=request.GET.get("full_name", ""),
            phone=request.GET.get("phone", ""),
            nid=request.GET.get("nid", ""),
            exclude_pk=request.GET.get("exclude") or None,
        )
        return JsonResponse(
            {
                "matches": [
                    {
                        "mrn": m.patient.mrn,
                        "name": m.patient.full_name,
                        "age": m.patient.age_display,
                        "phone": m.patient.phone,
                        "confidence": m.confidence,
                        "reason": str(m.reason),
                        "badge": m.badge_class,
                        "url": m.patient.get_absolute_url(),
                    }
                    for m in matches[:6]
                ]
            }
        )


class MergeView(DashboardPermissionMixin, View):
    permission_required = "patients.add_patientmerge"
    template_name = "patients/merge.html"
    active_menu = "patients"

    def get_pair(self):
        keep = get_object_or_404(Patient.objects.alive(), pk=self.kwargs["pk"])
        merge = get_object_or_404(Patient.objects.alive(), pk=self.kwargs["other_pk"])
        return keep, merge

    def render_page(self, form, keep, merge):
        return render(
            self.request,
            self.template_name,
            {
                "form": form,
                "keep": keep,
                "merge": merge,
                "active_menu": self.active_menu,
                "page_title": _("Merge two records"),
                "breadcrumbs": [
                    {"label": _("Patients"), "url": reverse("patients:list")},
                    {"label": _("Merge")},
                ],
            },
        )

    def get(self, request, pk, other_pk):
        keep, merge = self.get_pair()
        return self.render_page(MergeForm(), keep, merge)

    def post(self, request, pk, other_pk):
        keep, merge = self.get_pair()
        form = MergeForm(request.POST)
        if not form.is_valid():
            return self.render_page(form, keep, merge)
        try:
            services.merge_patients(
                keep=keep, merge=merge, actor=request.user, reason=form.cleaned_data["reason"]
            )
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect("patients:detail", pk=keep.pk)
        messages.success(
            request,
            _("%(old)s merged into %(new)s.") % {"old": merge.mrn, "new": keep.mrn},
        )
        return redirect("patients:detail", pk=keep.pk)


class PossibleDuplicatesView(DashboardPermissionMixin, TemplateView):
    """Records that look like the same person, for someone to work through."""

    template_name = "patients/duplicates.html"
    permission_required = "patients.view_patient"
    page_title = _("Possible duplicates")
    active_menu = "patient_duplicates"

    def get_context_data(self, **kwargs):
        from django.db.models import Count

        context = super().get_context_data(**kwargs)
        active = Patient.objects.active()

        pairs = []
        # The national ID is encrypted: the same ID is found by its fingerprint, and shown decrypted.
        for field, shown, label in [
            ("phone", "phone", _("same phone")),
            ("nid_digest", "nid", _("same national ID")),
        ]:
            repeated = (
                active.exclude(**{field: ""})
                .values(field)
                .annotate(n=Count("id"))
                .filter(n__gt=1)
                .values_list(field, flat=True)[:50]
            )
            for value in repeated:
                rows = list(active.filter(**{field: value}).order_by("registered_on")[:5])
                if len(rows) > 1:
                    pairs.append({"reason": label, "value": getattr(rows[0], shown), "patients": rows})

        context["groups"] = pairs
        context["can_merge"] = self.request.user.has_perm("patients.add_patientmerge")
        context["breadcrumbs"] = [
            {"label": _("Patients"), "url": reverse("patients:list")},
            {"label": _("Possible duplicates")},
        ]
        return context


# ----------------------------------------------------------------- patient card


class PatientCardView(DashboardPermissionMixin, TemplateView):
    """A printable card with a QR code that resolves to the record."""

    template_name = "patients/card.html"
    permission_required = "patients.view_patient"
    active_menu = "patients"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        patient = get_object_or_404(Patient.objects.alive().select_related("branch"), pk=self.kwargs["pk"])
        context["patient"] = patient
        context["page_title"] = _("Patient card")
        return context


class PatientQRView(DashboardPermissionMixin, View):
    """The QR itself, as SVG so it prints sharply at any size."""

    permission_required = "patients.view_patient"

    def get(self, request, pk):
        patient = get_object_or_404(Patient.objects.alive(), pk=pk)
        image = qrcode.make(
            patient.card_payload(),
            image_factory=qrcode.image.svg.SvgPathImage,
            box_size=10,
            border=2,
        )
        buffer = io.BytesIO()
        image.save(buffer)
        return HttpResponse(buffer.getvalue(), content_type="image/svg+xml")


class PatientLookupView(DashboardPermissionMixin, View):
    """Scan a card, land on the record. Follows merges to the surviving one."""

    permission_required = "patients.view_patient"

    def get(self, request):
        raw = (request.GET.get("code") or "").strip()
        mrn = raw.split(":")[-1] if ":" in raw else raw
        patient = services.resolve_mrn(request.tenant, mrn)
        if patient is None:
            messages.error(request, _("No patient with that number."))
            return redirect("patients:list")
        return redirect("patients:detail", pk=patient.pk)
