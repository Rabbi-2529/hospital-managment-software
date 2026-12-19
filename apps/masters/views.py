"""Master-data screens.

Every list is served by the same handful of views, driven by `registry.py`. They are
permission-checked against the model behind the spec, so a role that can see wards but
not edit them gets a read-only screen without anyone wiring that up per list.
"""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import ProtectedError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardMixin, DashboardPermissionMixin
from apps.core.navigation import menu_keys

from . import io as sheets
from .forms import DocumentSeriesForm, ImportForm, ServicePriceForm, form_for
from .models import Bed, BedStatus, Branch, DocumentSeries, Service, ServicePrice, Ward
from .registry import get_spec, specs_by_group
from .services import SETUP_STEPS


class SpecMixin:
    """Resolves `slug` to a spec and checks the permission that goes with it."""

    action = "view"

    def setup(self, request, *args, **kwargs):
        super().setup(request, *args, **kwargs)
        self.spec = get_spec(kwargs.get("slug"))
        if self.spec is None:
            raise Http404("No such master list.")
        self.export_filename = self.spec.slug
        # A list with a menu entry of its own lights that one, not "All lists".
        self.active_menu = self.spec.slug if self.spec.slug in menu_keys() else "masters"

    def has_permission(self):
        return self.request.user.has_perm(self.spec.perm(self.action))

    def get_permission_required(self):
        return [self.spec.perm(self.action)]

    def spec_context(self):
        user = self.request.user
        return {
            "spec": self.spec,
            "can_add": user.has_perm(self.spec.perm("add")),
            "can_change": user.has_perm(self.spec.perm("change")),
            "can_delete": user.has_perm(self.spec.perm("delete")),
        }


class MasterIndexView(DashboardMixin, TemplateView):
    """One page listing every master, so setup has a single starting point."""

    template_name = "masters/index.html"
    page_title = _("Master data")
    active_menu = "masters"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        groups = {}
        for group, specs in specs_by_group().items():
            visible = [s for s in specs if user.has_perm(s.perm("view"))]
            if visible:
                groups[group] = [{"spec": s, "count": s.model.objects.count()} for s in visible]
        context["groups"] = groups
        context["steps"] = [
            {
                "key": key,
                "label": label,
                "url": reverse(url_name, kwargs=url_kwargs),
                "done": self._step_done(key),
            }
            for key, label, url_name, url_kwargs in SETUP_STEPS
            if user.has_perm(f"masters.add_{key}")
        ]
        return context

    def _step_done(self, key):
        models = {"branch": Branch, "ward": Ward, "service": Service}
        if key == "department":
            from .models import Department

            return Department.objects.exists()
        model = models.get(key)
        return model.objects.exists() if model else False


class MasterListView(SpecMixin, DashboardPermissionMixin, TemplateView):
    template_name = "masters/list.html"
    active_menu = "masters"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(self.spec_context())
        context["page_title"] = self.spec.plural
        context["breadcrumbs"] = [
            {"label": _("Master data"), "url": reverse("masters:index")},
            {"label": self.spec.plural},
        ]
        context["blockers"] = [
            get_spec(slug) for slug in self.spec.requires if not get_spec(slug).model.objects.exists()
        ]
        context["column_names"] = [column.name for column in self.spec.columns]
        return context


class MasterTableView(SpecMixin, ServerSideDataTableView):
    """Server-side rows for whichever list the slug names."""

    def check_permission(self, request):
        if not request.user.has_perm(self.spec.perm("view")):
            raise PermissionDenied("You cannot see this list.")

    def get_columns(self):
        """The spec's columns plus the row's own links.

        Built here rather than in the registry so every list gets the same buttons, and
        so each one reflects what *this* person may do: a reader sees "Open" and
        nothing else, without the template having to work it out per row.
        """
        return [
            *self.spec.columns,
            DataTableColumn("actions", searchable=False, orderable=False, title="", render=self._row_links),
        ]

    def _row_links(self, obj, _view):
        user = self.request.user
        links = {}
        if self.spec.slug == "services" and user.has_perm("masters.view_service"):
            links["detail"] = reverse("masters:service_detail", kwargs={"pk": obj.pk})
        if user.has_perm(self.spec.perm("change")):
            links["edit"] = self.spec.url("edit", pk=obj.pk)
        if user.has_perm(self.spec.perm("delete")):
            links["remove"] = self.spec.url("delete", pk=obj.pk)
        return links

    def get_base_queryset(self):
        return self.spec.queryset()


class MasterFormView(SpecMixin, DashboardPermissionMixin, View):
    template_name = "masters/form.html"
    active_menu = "masters"

    @property
    def action(self):
        return "change" if self.kwargs.get("pk") else "add"

    def get_object(self):
        pk = self.kwargs.get("pk")
        if pk is None:
            return None
        return get_object_or_404(self.spec.queryset(), pk=pk)

    def render_form(self, form, instance):
        context = {
            **self.spec_context(),
            "form": form,
            "object": instance,
            "page_title": (
                _("Edit %(thing)s") % {"thing": self.spec.title.lower()}
                if instance
                else _("New %(thing)s") % {"thing": self.spec.title.lower()}
            ),
            "active_menu": self.active_menu,
            "breadcrumbs": [
                {"label": _("Master data"), "url": reverse("masters:index")},
                {"label": self.spec.plural, "url": self.spec.url("list")},
                {"label": str(instance) if instance else _("New")},
            ],
        }
        return render(self.request, self.template_name, context)

    def get(self, request, *args, **kwargs):
        instance = self.get_object()
        form = form_for(self.spec)(instance=instance, tenant=request.tenant, branch=request.branch)
        return self.render_form(form, instance)

    def post(self, request, *args, **kwargs):
        instance = self.get_object()
        form = form_for(self.spec)(
            request.POST, instance=instance, tenant=request.tenant, branch=request.branch
        )
        if not form.is_valid():
            return self.render_form(form, instance)
        form.save()
        messages.success(request, _("%(thing)s saved.") % {"thing": self.spec.title})
        if "save_and_add" in request.POST:
            return redirect(self.spec.url("add"))
        return redirect(self.spec.url("list"))


class MasterDeleteView(SpecMixin, DashboardPermissionMixin, View):
    action = "delete"
    template_name = "masters/confirm_delete.html"
    active_menu = "masters"

    def get(self, request, *args, **kwargs):
        obj = get_object_or_404(self.spec.queryset(), pk=kwargs["pk"])
        return render(
            request,
            self.template_name,
            {
                **self.spec_context(),
                "object": obj,
                "active_menu": self.active_menu,
                "page_title": _("Delete %(thing)s") % {"thing": self.spec.title.lower()},
            },
        )

    def post(self, request, *args, **kwargs):
        obj = get_object_or_404(self.spec.queryset(), pk=kwargs["pk"])
        label = str(obj)
        try:
            obj.delete()
        except ProtectedError:
            messages.error(
                request,
                _("%(thing)s is in use elsewhere, so it cannot be removed. Mark it inactive instead.")
                % {"thing": label},
            )
            return redirect(self.spec.url("list"))
        messages.success(request, _("%(thing)s removed.") % {"thing": label})
        return redirect(self.spec.url("list"))


class MasterImportView(SpecMixin, DashboardPermissionMixin, View):
    action = "add"
    template_name = "masters/import.html"
    active_menu = "masters"

    def render_page(self, form, result=None):
        return render(
            self.request,
            self.template_name,
            {
                **self.spec_context(),
                "form": form,
                "result": result,
                "active_menu": self.active_menu,
                "page_title": _("Import %(things)s") % {"things": self.spec.plural.lower()},
                "breadcrumbs": [
                    {"label": _("Master data"), "url": reverse("masters:index")},
                    {"label": self.spec.plural, "url": self.spec.url("list")},
                    {"label": _("Import")},
                ],
            },
        )

    def get(self, request, *args, **kwargs):
        if not self.spec.import_fields:
            messages.info(request, _("This list cannot be imported from a spreadsheet."))
            return redirect(self.spec.url("list"))
        return self.render_page(ImportForm())

    def post(self, request, *args, **kwargs):
        form = ImportForm(request.POST, request.FILES)
        if not form.is_valid():
            return self.render_page(form)
        result = sheets.import_rows(
            self.spec,
            form.cleaned_data["file"],
            tenant=request.tenant,
            update_existing=form.cleaned_data["update_existing"],
        )
        if result.ok:
            messages.success(
                request,
                _("%(created)s added and %(updated)s updated.")
                % {"created": result.created, "updated": result.updated},
            )
            return redirect(self.spec.url("list"))
        return self.render_page(form, result)


class MasterTemplateView(SpecMixin, DashboardPermissionMixin, View):
    action = "add"

    def get(self, request, *args, **kwargs):
        if not self.spec.import_fields:
            raise Http404("This list has no import template.")
        return sheets.template_response(self.spec)


class MasterExportView(SpecMixin, DashboardPermissionMixin, View):
    def get(self, request, *args, **kwargs):
        return sheets.export_response(self.spec, self.spec.queryset())


# ------------------------------------------------------------- service pricing


class ServiceDetailView(DashboardPermissionMixin, TemplateView):
    """A service and the branch prices hanging off it."""

    template_name = "masters/service_detail.html"
    permission_required = "masters.view_service"
    active_menu = "masters"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        service = get_object_or_404(Service.objects.select_related("category", "tax"), pk=self.kwargs["pk"])
        context["service"] = service
        context["prices"] = list(
            service.prices.select_related("branch").order_by("branch__name", "-effective_from")
        )
        context["price_form"] = ServicePriceForm(tenant=self.request.tenant)
        context["page_title"] = service.name
        context["can_change"] = self.request.user.has_perm("masters.change_service")
        context["breadcrumbs"] = [
            {"label": _("Master data"), "url": reverse("masters:index")},
            {"label": _("Services"), "url": reverse("masters:list", kwargs={"slug": "services"})},
            {"label": service.name},
        ]
        return context


class ServicePriceCreateView(DashboardPermissionMixin, View):
    permission_required = "masters.change_service"

    def post(self, request, pk):
        service = get_object_or_404(Service.objects.all(), pk=pk)
        form = ServicePriceForm(request.POST, tenant=request.tenant)
        if form.is_valid():
            ServicePrice.objects.update_or_create(
                tenant=request.tenant,
                service=service,
                branch=form.cleaned_data["branch"],
                effective_from=form.cleaned_data["effective_from"],
                defaults={"price": form.cleaned_data["price"]},
            )
            messages.success(request, _("Branch price saved."))
        else:
            for errors in form.errors.values():
                messages.error(request, errors.as_text())
        return redirect("masters:service_detail", pk=pk)


class ServicePriceDeleteView(DashboardPermissionMixin, View):
    permission_required = "masters.change_service"

    def post(self, request, pk, price_pk):
        get_object_or_404(ServicePrice.objects.filter(service_id=pk), pk=price_pk).delete()
        messages.success(request, _("Branch price removed."))
        return redirect("masters:service_detail", pk=pk)


# ------------------------------------------------------------ document numbering


class SeriesListView(DashboardPermissionMixin, TemplateView):
    template_name = "masters/series_list.html"
    permission_required = "masters.view_documentseries"
    active_menu = "series"
    page_title = _("Document numbering")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["series"] = list(DocumentSeries.objects.select_related("branch"))
        context["can_change"] = self.request.user.has_perm("masters.change_documentseries")
        context["breadcrumbs"] = [
            {"label": _("Master data"), "url": reverse("masters:index")},
            {"label": _("Document numbering")},
        ]
        return context


class SeriesFormView(DashboardPermissionMixin, View):
    permission_required = "masters.change_documentseries"
    template_name = "masters/series_form.html"
    active_menu = "masters"

    def get_object(self):
        pk = self.kwargs.get("pk")
        return get_object_or_404(DocumentSeries.objects.all(), pk=pk) if pk else None

    def render_page(self, form, instance):
        return render(
            self.request,
            self.template_name,
            {
                "form": form,
                "object": instance,
                "active_menu": self.active_menu,
                "page_title": _("Numbering") if instance else _("New series"),
                "breadcrumbs": [
                    {"label": _("Master data"), "url": reverse("masters:index")},
                    {"label": _("Document numbering"), "url": reverse("masters:series")},
                    {"label": str(instance) if instance else _("New")},
                ],
            },
        )

    def get(self, request, *args, **kwargs):
        instance = self.get_object()
        return self.render_page(DocumentSeriesForm(instance=instance, tenant=request.tenant), instance)

    def post(self, request, *args, **kwargs):
        instance = self.get_object()
        form = DocumentSeriesForm(request.POST, instance=instance, tenant=request.tenant)
        if not form.is_valid():
            return self.render_page(form, instance)
        form.save()
        messages.success(request, _("Numbering saved."))
        return redirect("masters:series")


# ----------------------------------------------------------------- ward overview


class WardBoardView(DashboardPermissionMixin, TemplateView):
    """Beds by ward, with their state.

    The live version arrives with IPD in Phase 13; this one proves the estate is set
    up correctly, which is the thing a hospital actually needs while configuring it.
    """

    template_name = "masters/ward_board.html"
    permission_required = "masters.view_bed"
    active_menu = "ward_board"
    page_title = _("Ward & bed board")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        branch = self.request.branch
        beds = (
            Bed.objects.select_related("room", "room__ward", "room__ward__floor", "bed_type")
            .filter(is_active=True)
            .order_by("room__ward__name", "room__number", "number")
        )
        if branch is not None:
            beds = beds.filter(room__ward__floor__block__branch=branch)

        wards = {}
        for bed in beds:
            wards.setdefault(bed.room.ward, []).append(bed)
        context["wards"] = [{"ward": ward, "beds": rows} for ward, rows in wards.items()]
        context["totals"] = {
            label: sum(1 for bed in beds if bed.status == value) for value, label in BedStatus.choices
        }
        context["breadcrumbs"] = [
            {"label": _("Master data"), "url": reverse("masters:index")},
            {"label": _("Ward & bed board")},
        ]
        return context
