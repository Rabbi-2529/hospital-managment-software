"""The laboratory's screens: the worklist, result entry, verification, the report."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardPermissionMixin
from apps.core.tenancy import tenant_context
from apps.masters.models import Branch
from apps.patients.models import Patient
from apps.staff.models import Doctor
from apps.tenants.models import Tenant

from . import barcode, services
from .forms import LabOrderForm, LabTestForm, ParameterForm, ReferenceRangeForm
from .models import (
    LabOrder,
    LabPackage,
    LabParameter,
    LabResult,
    LabSection,
    LabTest,
    OrderStatus,
    Sample,
    Urgency,
)

# -------------------------------------------------------------- the catalogue


class LabTestTable(ServerSideDataTableView):
    model = LabTest
    permission_required = "lab.view_labtest"
    export_filename = "lab-tests"
    default_order = ("name",)
    columns = [
        DataTableColumn("name", title="Test"),
        DataTableColumn("code", title="Code"),
        DataTableColumn("section", field="section__name", title="Section"),
        DataTableColumn("specimen", title="Specimen", render=lambda o, v: o.get_specimen_display()),
        DataTableColumn(
            "parameters",
            searchable=False,
            orderable=False,
            title="Parameters",
            render=lambda o, v: o.parameters.count(),
        ),
        DataTableColumn("turnaround_hours", title="TAT (h)"),
        DataTableColumn(
            "is_active",
            searchable=False,
            title="Active",
            render=lambda o, v: "Yes" if o.is_active else "No",
        ),
        DataTableColumn(
            "actions",
            searchable=False,
            orderable=False,
            title="",
            render=lambda o, v: reverse("lab:test_detail", kwargs={"pk": o.pk}),
        ),
    ]

    def get_base_queryset(self):
        queryset = LabTest.objects.select_related("section")
        if self.request.GET.get("section"):
            queryset = queryset.filter(section_id=self.request.GET["section"])
        return queryset


class CatalogueView(DashboardPermissionMixin, TemplateView):
    template_name = "lab/catalogue.html"
    permission_required = "lab.view_labtest"
    page_title = _("Test catalogue")
    active_menu = "lab_catalogue"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            {
                "sections": list(LabSection.objects.active()),
                "packages": list(LabPackage.objects.active().prefetch_related("tests")),
                "can_add": self.request.user.has_perm("lab.add_labtest"),
            }
        )
        return context


class TestFormView(DashboardPermissionMixin, View):
    template_name = "lab/test_form.html"
    permission_required = "lab.add_labtest"
    active_menu = "lab_catalogue"

    def get_object(self):
        if "pk" not in self.kwargs:
            return None
        return get_object_or_404(LabTest.objects.all(), pk=self.kwargs["pk"])

    def get(self, request, pk=None):
        test = self.get_object()
        return render(
            request,
            self.template_name,
            {
                "form": LabTestForm(instance=test, tenant=request.tenant),
                "object": test,
                "active_menu": self.active_menu,
                "page_title": str(test) if test else _("Add a test"),
                "breadcrumbs": [
                    {"label": _("Test catalogue"), "url": reverse("lab:catalogue")},
                    {"label": str(test) if test else _("New")},
                ],
            },
        )

    def post(self, request, pk=None):
        test = self.get_object()
        form = LabTestForm(request.POST, instance=test, tenant=request.tenant)
        if not form.is_valid():
            return render(
                request,
                self.template_name,
                {
                    "form": form,
                    "object": test,
                    "active_menu": self.active_menu,
                    "page_title": str(test) if test else _("Add a test"),
                },
            )
        test = form.save()
        messages.success(request, _("Saved."))
        return redirect("lab:test_detail", pk=test.pk)


class TestDetailView(DashboardPermissionMixin, TemplateView):
    """A test and its parameters, with the reference ranges under each."""

    template_name = "lab/test_detail.html"
    permission_required = "lab.view_labtest"
    active_menu = "lab_catalogue"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        test = get_object_or_404(LabTest.objects.select_related("section", "service"), pk=self.kwargs["pk"])
        context.update(
            {
                "test": test,
                "parameters": list(test.parameters.prefetch_related("ranges").order_by("position", "pk")),
                "parameter_form": ParameterForm(tenant=test.tenant),
                "range_form": ReferenceRangeForm(tenant=test.tenant),
                "can_change": self.request.user.has_perm("lab.change_labtest"),
                "page_title": test.name,
                "breadcrumbs": [
                    {"label": _("Test catalogue"), "url": reverse("lab:catalogue")},
                    {"label": test.name},
                ],
            }
        )
        return context


class ParameterAddView(DashboardPermissionMixin, View):
    permission_required = "lab.add_labparameter"

    def post(self, request, pk):
        test = get_object_or_404(LabTest.objects.all(), pk=pk)
        form = ParameterForm(request.POST, tenant=request.tenant)
        if form.is_valid():
            parameter = form.save(commit=False)
            parameter.tenant = request.tenant
            parameter.test = test
            parameter.save()
            messages.success(request, _("Parameter added."))
        else:
            for field, errors in form.errors.items():
                messages.error(request, f"{field}: {errors[0]}")
        return redirect("lab:test_detail", pk=pk)


class ParameterDeleteView(DashboardPermissionMixin, View):
    permission_required = "lab.delete_labparameter"

    def post(self, request, pk, parameter_pk):
        parameter = get_object_or_404(LabParameter.objects.filter(test_id=pk), pk=parameter_pk)
        if parameter.results.exists():
            # Results point at it. Retire it instead of orphaning old reports.
            parameter.is_active = False
            parameter.save(update_fields=["is_active", "updated_at"])
            messages.info(request, _("Retired; past results still name it."))
        else:
            parameter.delete()
            messages.success(request, _("Removed."))
        return redirect("lab:test_detail", pk=pk)


class RangeAddView(DashboardPermissionMixin, View):
    permission_required = "lab.add_labreferencerange"

    def post(self, request, pk, parameter_pk):
        parameter = get_object_or_404(LabParameter.objects.filter(test_id=pk), pk=parameter_pk)
        form = ReferenceRangeForm(request.POST, tenant=request.tenant)
        if form.is_valid():
            reference = form.save(commit=False)
            reference.tenant = request.tenant
            reference.parameter = parameter
            reference.save()
            messages.success(request, _("Reference range added."))
        else:
            for field, errors in form.errors.items():
                messages.error(request, f"{field}: {errors[0]}")
        return redirect("lab:test_detail", pk=pk)


class RangeDeleteView(DashboardPermissionMixin, View):
    permission_required = "lab.delete_labreferencerange"

    def post(self, request, pk, range_pk):
        from .models import LabReferenceRange

        reference = get_object_or_404(LabReferenceRange.objects.all(), pk=range_pk)
        reference.delete()
        messages.success(request, _("Removed."))
        return redirect("lab:test_detail", pk=pk)


# ------------------------------------------------------------------ orders


class LabOrderTable(ServerSideDataTableView):
    model = LabOrder
    permission_required = "lab.view_laborder"
    export_filename = "lab-orders"
    default_order = ("-ordered_at",)
    columns = [
        DataTableColumn("number", title="No."),
        DataTableColumn("ordered_at", title="Ordered"),
        DataTableColumn("patient", field="patient__full_name", title="Patient"),
        DataTableColumn("mrn", field="patient__mrn", title="MRN"),
        DataTableColumn("doctor", field="doctor__user__full_name", title="Doctor"),
        DataTableColumn("urgency", title="Urgency", render=lambda o, v: o.get_urgency_display()),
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
            render=lambda o, v: reverse("lab:order_detail", kwargs={"pk": o.pk}),
        ),
    ]

    def get_base_queryset(self):
        queryset = LabOrder.objects.select_related("patient", "doctor__user")
        params = self.request.GET
        if params.get("status"):
            queryset = queryset.filter(status=params["status"])
        if params.get("urgency"):
            queryset = queryset.filter(urgency=params["urgency"])
        if params.get("overdue"):
            queryset = queryset.overdue()
        return queryset


class WorklistView(DashboardPermissionMixin, TemplateView):
    """The bench's own screen: what is waiting at each step.

    Columns rather than a filtered list, because the question a technician asks is
    "what is there to do?", not "show me orders with status X".
    """

    template_name = "lab/worklist.html"
    permission_required = "lab.view_laborder"
    page_title = _("Laboratory")
    active_menu = "lab"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        base = LabOrder.objects.select_related("patient", "doctor__user").prefetch_related("items__test")
        if self.request.GET.get("section"):
            base = base.filter(items__test__section_id=self.request.GET["section"]).distinct()

        context.update(
            {
                "to_collect": list(base.filter(status=OrderStatus.ORDERED)[:40]),
                "in_process": list(
                    base.filter(status__in=(OrderStatus.COLLECTED, OrderStatus.IN_PROCESS))[:40]
                ),
                "to_verify": list(base.filter(status=OrderStatus.ENTERED)[:40]),
                "to_release": list(base.filter(status=OrderStatus.VERIFIED)[:40]),
                "overdue": list(base.overdue()[:20]),
                "sections": list(LabSection.objects.active()),
                "can_change": self.request.user.has_perm("lab.change_laborder"),
                "released_today": LabOrder.objects.released()
                .filter(released_at__date=timezone.localdate())
                .count(),
            }
        )
        return context


class OrderListView(DashboardPermissionMixin, TemplateView):
    template_name = "lab/order_list.html"
    permission_required = "lab.view_laborder"
    page_title = _("Lab orders")
    active_menu = "lab_orders"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            {
                "statuses": OrderStatus.choices,
                "urgencies": Urgency.choices,
                "can_add": self.request.user.has_perm("lab.add_laborder"),
            }
        )
        return context


class OrderCreateView(DashboardPermissionMixin, View):
    template_name = "lab/order_form.html"
    permission_required = "lab.add_laborder"
    active_menu = "lab_orders"

    def context(self, form):
        return {
            "form": form,
            "tests": list(
                LabTest.objects.active().select_related("section").order_by("section__position", "name")
            ),
            "packages": list(LabPackage.objects.active().prefetch_related("tests")),
            "active_menu": self.active_menu,
            "page_title": _("New lab order"),
            "breadcrumbs": [
                {"label": _("Lab orders"), "url": reverse("lab:order_list")},
                {"label": _("New")},
            ],
        }

    def get(self, request):
        initial = {}
        if request.GET.get("patient"):
            initial["patient"] = request.GET["patient"]
        return render(
            request,
            self.template_name,
            self.context(LabOrderForm(initial=initial, tenant=request.tenant, branch=request.branch)),
        )

    def post(self, request):
        form = LabOrderForm(request.POST, tenant=request.tenant, branch=request.branch)
        if not form.is_valid():
            return render(request, self.template_name, self.context(form))

        data = form.cleaned_data
        try:
            order = services.place_order(
                tenant=request.tenant,
                patient=data["patient"],
                branch=data["branch"],
                doctor=data.get("doctor"),
                tests=data["tests"],
                packages=data.get("packages") or [],
                actor=request.user,
                urgency=data["urgency"],
                clinical_note=data.get("clinical_note", ""),
                referred_by=data.get("referred_by", ""),
            )
        except ValidationError as exc:
            for message in exc.messages:
                messages.error(request, message)
            return render(request, self.template_name, self.context(form))

        messages.success(request, _("Order %(number)s taken.") % {"number": order.number})
        return redirect("lab:order_detail", pk=order.pk)


class OrderDetailView(DashboardPermissionMixin, TemplateView):
    template_name = "lab/order_detail.html"
    permission_required = "lab.view_laborder"
    active_menu = "lab"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        order = get_object_or_404(
            LabOrder.objects.select_related("patient", "doctor__user", "branch", "consultation"),
            pk=self.kwargs["pk"],
        )
        user = self.request.user
        may_see = (
            order.is_released or user.has_perm("lab.change_labresult") or user.has_perm("lab.verify_laborder")
        )
        context.update(
            {
                "order": order,
                "items": list(order.items.select_related("test__section")),
                "samples": list(order.samples.all()),
                # Until release, only the laboratory sees a number. Anybody else is
                # told where the order has got to, and nothing they could act on.
                "may_see_results": may_see,
                "rows": services.result_rows(order) if may_see else [],
                "results": list(order.results.select_related("test", "parameter")) if may_see else [],
                "can_enter": self.request.user.has_perm("lab.change_labresult"),
                "can_type": self.request.user.has_perm("lab.change_labresult")
                and order.status not in (OrderStatus.ORDERED, OrderStatus.RELEASED, OrderStatus.CANCELLED),
                "can_verify": self.request.user.has_perm("lab.verify_laborder"),
                "can_release": self.request.user.has_perm("lab.release_laborder"),
                "page_title": order.number or str(order.pk),
                "breadcrumbs": [
                    {"label": _("Laboratory"), "url": reverse("lab:worklist")},
                    {"label": order.patient.full_name},
                ],
            }
        )
        return context


class CollectView(DashboardPermissionMixin, View):
    permission_required = "lab.change_laborder"

    def post(self, request, pk):
        order = get_object_or_404(LabOrder.objects.all(), pk=pk)
        try:
            sample = services.collect_sample(
                order, actor=request.user, container=request.POST.get("container", "")
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("lab:order_detail", pk=pk)
        messages.success(request, _("Sample %(barcode)s collected.") % {"barcode": sample.barcode})
        if request.POST.get("print"):
            return redirect("lab:sample_label", pk=sample.pk)
        return redirect("lab:order_detail", pk=pk)


class ReceiveView(DashboardPermissionMixin, View):
    permission_required = "lab.change_laborder"

    def post(self, request, pk, sample_pk):
        sample = get_object_or_404(Sample.objects.filter(order_id=pk), pk=sample_pk)
        services.receive_sample(sample, actor=request.user)
        messages.success(request, _("Received."))
        return redirect("lab:order_detail", pk=pk)


class RejectSampleView(DashboardPermissionMixin, View):
    permission_required = "lab.change_laborder"

    def post(self, request, pk, sample_pk):
        sample = get_object_or_404(Sample.objects.filter(order_id=pk), pk=sample_pk)
        try:
            services.reject_sample(sample, reason=request.POST.get("reason", ""), actor=request.user)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("lab:order_detail", pk=pk)
        messages.warning(request, _("Rejected. The sample has to be taken again."))
        return redirect("lab:order_detail", pk=pk)


class EnterResultsView(DashboardPermissionMixin, View):
    permission_required = "lab.change_labresult"

    def post(self, request, pk):
        order = get_object_or_404(LabOrder.objects.all(), pk=pk)
        values = {
            key.removeprefix("p_"): value for key, value in request.POST.items() if key.startswith("p_")
        }
        try:
            saved = services.enter_results(order, values, actor=request.user)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("lab:order_detail", pk=pk)
        messages.success(request, _("%(n)s value(s) saved.") % {"n": len(saved)})
        return redirect("lab:order_detail", pk=pk)


class VerifyView(DashboardPermissionMixin, View):
    """A separate act from entry, deliberately. See `services.verify`."""

    permission_required = "lab.verify_laborder"

    def post(self, request, pk):
        order = get_object_or_404(LabOrder.objects.all(), pk=pk)
        try:
            services.verify(order, actor=request.user)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("lab:order_detail", pk=pk)
        messages.success(request, _("Verified."))
        return redirect("lab:order_detail", pk=pk)


class ReleaseView(DashboardPermissionMixin, View):
    permission_required = "lab.release_laborder"

    def post(self, request, pk):
        order = get_object_or_404(LabOrder.objects.all(), pk=pk)
        try:
            services.release(order, actor=request.user)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("lab:order_detail", pk=pk)
        messages.success(request, _("Released. The doctor can see it now."))
        return redirect("lab:report", pk=pk)


class AmendResultView(DashboardPermissionMixin, View):
    # The pathologist's permission, not the bench's. Rewriting a released number is
    # releasing a new one, and must not be the way around the sign-off.
    permission_required = "lab.release_laborder"

    def post(self, request, pk, result_pk):
        result = get_object_or_404(LabResult.objects.filter(order_id=pk), pk=result_pk)
        try:
            services.amend_result(
                result,
                value=request.POST.get("value", ""),
                reason=request.POST.get("reason", ""),
                actor=request.user,
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("lab:order_detail", pk=pk)
        messages.success(request, _("Corrected, with the previous value kept."))
        return redirect("lab:order_detail", pk=pk)


class CriticalCallView(DashboardPermissionMixin, View):
    permission_required = "lab.change_labresult"

    def post(self, request, pk, result_pk):
        result = get_object_or_404(LabResult.objects.filter(order_id=pk), pk=result_pk)
        services.record_critical_call(result, told_to=request.POST.get("told_to", ""), actor=request.user)
        messages.success(request, _("Recorded who was told."))
        return redirect("lab:order_detail", pk=pk)


class CancelOrderView(DashboardPermissionMixin, View):
    permission_required = "lab.change_laborder"

    def post(self, request, pk):
        order = get_object_or_404(LabOrder.objects.all(), pk=pk)
        try:
            services.cancel_order(order, reason=request.POST.get("reason", ""), actor=request.user)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, _("Cancelled."))
        return redirect("lab:order_detail", pk=pk)


# ----------------------------------------------------------------- reports


class ReportView(DashboardPermissionMixin, TemplateView):
    """The printed report. Only a released order has one."""

    template_name = "lab/print/report.html"
    permission_required = "lab.view_laborder"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        order = get_object_or_404(
            LabOrder.objects.select_related("patient", "doctor__user", "branch"),
            pk=self.kwargs["pk"],
        )
        if not order.is_released and not self.request.user.has_perm("lab.change_laborder"):
            # An unreleased report is not a report. Only the lab may see a draft.
            raise Http404("That report has not been released.")
        context.update(report_sheet(order, self.request))
        return context


class PublicVerifyView(TemplateView):
    """Scan the QR on a printed report and see whether it is genuine.

    Deliberately thin: it confirms that a report with this number was released on
    this date for a patient with these initials, and nothing else. A full result
    behind an unauthenticated URL would be a patient's blood work on the open web.
    """

    template_name = "lab/verify.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        token = self.kwargs.get("token") or ""
        slug = self.kwargs.get("slug") or ""
        order = None
        if len(token) >= 16:
            # The QR carries the hospital, so this resolves a tenant and works
            # inside it rather than reaching across every hospital's data. No
            # tenancy bypass: a public endpoint is the last place one belongs.
            tenant = Tenant.objects.filter(slug=slug, is_active=True).first()
            if tenant is not None:
                with tenant_context(tenant):
                    order = (
                        LabOrder.objects.filter(verify_token=token, status=OrderStatus.RELEASED)
                        .select_related("patient", "branch")
                        .first()
                    )
        context["order"] = order
        context["initials"] = _initials(order.patient.full_name) if order else ""
        return context


def _initials(name):
    return " ".join(part[0].upper() for part in (name or "").split() if part)


def report_sheet(order, request):
    """Group results by test and section, which is how a report reads."""
    grouped = {}
    for result in order.results.select_related("test__section", "parameter").order_by(
        "test__section__position", "test__name", "parameter__position"
    ):
        grouped.setdefault(result.test, []).append(result)
    verify_url = (
        request.build_absolute_uri(
            reverse(
                "lab:verify",
                kwargs={"slug": order.tenant.slug, "token": order.verify_token},
            )
        )
        if order.verify_token
        else ""
    )
    return {
        "order": order,
        "grouped": [{"test": test, "results": rows} for test, rows in grouped.items()],
        "verify_url": verify_url,
        "has_critical": order.has_critical,
    }


class OrderQrView(DashboardPermissionMixin, View):
    """The verification QR, drawn here rather than fetched from a QR service.

    A third-party image URL would carry a live verification token and the hospital's
    own domain to someone else's server every time a report is printed. Generating
    it locally costs a few milliseconds and leaks nothing.
    """

    permission_required = "lab.view_laborder"

    def get(self, request, pk):
        import io as _io

        import qrcode
        import qrcode.image.svg

        order = get_object_or_404(LabOrder.objects.all(), pk=pk)
        if not order.verify_token:
            raise Http404("That order has no verification code.")
        url = request.build_absolute_uri(
            reverse("lab:verify", kwargs={"slug": order.tenant.slug, "token": order.verify_token})
        )
        image = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
        buffer = _io.BytesIO()
        image.save(buffer)
        return HttpResponse(buffer.getvalue(), content_type="image/svg+xml")


class SampleLabelView(DashboardPermissionMixin, TemplateView):
    """The sticker for the tube. The only thing that travels with the specimen."""

    template_name = "lab/print/label.html"
    permission_required = "lab.view_laborder"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        sample = get_object_or_404(Sample.objects.select_related("order__patient"), pk=self.kwargs["pk"])
        context.update(
            {
                "sample": sample,
                "order": sample.order,
                "patient": sample.order.patient,
                "bars": barcode.bars(sample.barcode),
            }
        )
        return context


class TrendView(DashboardPermissionMixin, View):
    """One parameter's history for a patient. The comparison chart."""

    permission_required = "lab.view_labresult"

    def get(self, request, patient_pk, parameter_pk):
        patient = get_object_or_404(Patient.objects.active(), pk=patient_pk)
        parameter = get_object_or_404(LabParameter.objects.all(), pk=parameter_pk)
        rows = services.history_for(patient, parameter)
        return JsonResponse(
            {
                "parameter": str(parameter),
                "unit": parameter.unit,
                "labels": [
                    (
                        timezone.localtime(r.order.released_at).strftime("%d %b %y")
                        if r.order.released_at
                        else ""
                    )
                    for r in rows
                ],
                "values": [float(r.value_numeric) if r.value_numeric is not None else None for r in rows],
                "flags": [r.flag for r in rows],
                "low": float(rows[-1].range_low) if rows and rows[-1].range_low is not None else None,
                "high": float(rows[-1].range_high) if rows and rows[-1].range_high is not None else None,
            }
        )


class TurnaroundView(DashboardPermissionMixin, TemplateView):
    """Are we keeping the promise the catalogue makes?"""

    template_name = "lab/turnaround.html"
    permission_required = "lab.view_laborder"
    page_title = _("Turnaround")
    active_menu = "lab"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        since = timezone.now() - timezone.timedelta(days=30)
        released = list(
            LabOrder.objects.released()
            .filter(released_at__gte=since, collected_at__isnull=False)
            .prefetch_related("items__test")
        )
        rows = []
        for section in LabSection.objects.active():
            orders = [o for o in released if any(i.test.section_id == section.pk for i in o.items.all())]
            times = [o.turnaround_hours for o in orders if o.turnaround_hours is not None]
            promised = [max((i.test.turnaround_hours for i in o.items.all()), default=24) for o in orders]
            within = sum(1 for actual, target in zip(times, promised, strict=False) if actual <= target)
            rows.append(
                {
                    "section": section,
                    "count": len(times),
                    "average": round(sum(times) / len(times), 1) if times else None,
                    "slowest": max(times) if times else None,
                    "on_time": round(within / len(times) * 100) if times else None,
                }
            )
        context.update(
            {
                "rows": rows,
                "overdue": list(LabOrder.objects.overdue().select_related("patient")[:20]),
                "counts": LabOrder.objects.filter(ordered_at__gte=since).aggregate(
                    total=Count("pk"),
                    released=Count("pk", filter=Q(status=OrderStatus.RELEASED)),
                ),
            }
        )
        return context


class PatientLabView(DashboardPermissionMixin, TemplateView):
    """Everything this patient has had done, newest first."""

    template_name = "lab/patient.html"
    permission_required = "lab.view_laborder"
    active_menu = "lab"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        patient = get_object_or_404(Patient.objects.active(), pk=self.kwargs["patient_pk"])
        orders = list(
            LabOrder.objects.filter(patient=patient)
            .select_related("doctor__user")
            .prefetch_related("items__test", "results__parameter")
        )
        # Parameters this patient has more than one value for are the ones worth
        # charting; one reading is a number, several are a picture.
        seen = {}
        for order in orders:
            if not order.is_released:
                continue
            for result in order.results.all():
                if result.value_numeric is not None:
                    seen.setdefault(result.parameter, 0)
                    seen[result.parameter] += 1
        context.update(
            {
                "patient": patient,
                "orders": orders,
                "trendable": [p for p, n in sorted(seen.items(), key=lambda kv: -kv[1]) if n > 1][:12],
                "page_title": patient.full_name,
                "breadcrumbs": [
                    {"label": _("Laboratory"), "url": reverse("lab:worklist")},
                    {"label": patient.full_name},
                ],
            }
        )
        return context


def doctors():
    return list(Doctor.objects.alive())


def branches():
    return list(Branch.objects.usable())
