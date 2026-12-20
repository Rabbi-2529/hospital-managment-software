"""The platform console: running the SaaS itself.

This is the only app that may look across hospitals, so almost everything here runs
inside `bypass_tenant()`. Reads are wrapped at the point of the query; writes go through
`apps.subscriptions.services`, which re-enters the right tenant's context and records
why the change happened.
"""

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DeleteView, FormView, TemplateView, UpdateView

from apps.core.datatables import DataTableColumn
from apps.core.tenancy import bypass_tenant, tenant_context
from apps.licensing import state as licensing
from apps.licensing.forms import InstallForm
from apps.licensing.models import InstalledLicence
from apps.subscriptions import services as billing
from apps.subscriptions.features import MODULES
from apps.subscriptions.models import InvoiceStatus, Plan, PlatformInvoice, SubscriptionEvent
from apps.subscriptions.states import BADGE_CLASS, AccessState
from apps.subscriptions.usage import usage_for
from apps.tenants.models import Tenant
from apps.tenants.services import SlugUnavailable, provision_hospital

from . import metrics
from .forms import (
    AnnouncementForm,
    AppDownloadForm,
    ChangePlanForm,
    DomainForm,
    ExtendForm,
    FeatureOverrideForm,
    ImpersonateForm,
    InvoiceForm,
    PaymentForm,
    PlanForm,
    PlatformIdentityForm,
    ReactivateForm,
    SetPasswordForm,
    SuspendForm,
    TenantForm,
    TicketAssignForm,
    TicketReplyForm,
)
from .middleware import SESSION_LOG_KEY, SESSION_TENANT_KEY
from .mixins import ConsoleBypassMixin, PlatformPermissionMixin, PlatformStaffMixin
from .models import (
    Announcement,
    AppDownload,
    AppKind,
    ImpersonationSession,
    PlatformIdentity,
    SupportTicket,
    TicketMessage,
    TicketStatus,
)
from .tables import PlatformDataTableView


def _client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return (forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR")) or None


def _require(request, perm):
    """Function views do their own check; class views use PlatformPermissionMixin."""
    if not getattr(request.user, "is_platform_staff", False) or not request.user.has_perm(perm):
        raise PermissionDenied("The platform console is for platform staff only.")


# =============================================================================== home
class ConsoleHome(ConsoleBypassMixin, PlatformStaffMixin, TemplateView):
    template_name = "platform/home.html"
    page_title = "Overview"
    active_menu = "platform_home"

    def get_context_data(self, **kwargs):
        from apps.public.models import SignupRequest, SignupStatus

        context = super().get_context_data(**kwargs)
        context["snapshot"] = metrics.dashboard_snapshot()
        with bypass_tenant():
            context["recent_events"] = list(
                SubscriptionEvent.all_objects.select_related("tenant", "actor")[:10]
            )
            context["open_tickets"] = SupportTicket.all_objects.filter(
                status__in=[TicketStatus.OPEN, TicketStatus.WAITING]
            ).count()
        context["pending_signups"] = SignupRequest.objects.filter(status=SignupStatus.VERIFIED).count()
        return context


# ============================================================================ hospitals
class TenantTable(PlatformDataTableView):
    model = Tenant
    permission_required = "tenants.view_tenant"
    export_filename = "hospitals"
    default_order = ("name",)
    columns = [
        DataTableColumn("name", title="Hospital"),
        DataTableColumn("slug", title="Address"),
        DataTableColumn("plan", field="plan__name", title="Plan"),
        DataTableColumn(
            "state",
            searchable=False,
            orderable=False,
            title="State",
            # The key, not the label: the template turns it into a badge, and a key is
            # a fixed vocabulary that is safe to put straight into a class name.
            render=lambda o, v: o.access_state,
        ),
        DataTableColumn(
            "ends",
            searchable=False,
            orderable=False,
            title="Until",
            render=lambda o, v: o.access_ends_on.strftime("%d %b %Y") if o.access_ends_on else "--",
        ),
        DataTableColumn("email", title="Contact"),
        DataTableColumn(
            "actions",
            searchable=False,
            orderable=False,
            title="",
            render=lambda o, v: reverse("platform:tenant_detail", args=[o.pk]),
        ),
    ]

    def get_base_queryset(self):
        return Tenant.objects.select_related("plan")

    def filter_queryset(self, queryset):
        """Access state is derived, so filtering on it happens in SQL via the annotation."""
        state = self.request.GET.get("state")
        if state:
            queryset = queryset.with_access_state().filter(access_state_sql=state)
        return queryset


class TenantListView(PlatformPermissionMixin, TemplateView):
    template_name = "platform/tenant_list.html"
    # The badge wording and colours come from the module that decides the state, so the
    # console cannot drift from the rule itself.
    state_labels = {s.value: str(s.label) for s in AccessState}
    state_classes = {str(k): v for k, v in BADGE_CLASS.items()}
    permission_required = "tenants.view_tenant"
    page_title = "Hospitals"
    active_menu = "platform_tenants"
    breadcrumbs = [{"label": "Hospitals"}]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["states"] = AccessState.choices
        context["state_counts"] = metrics.state_counts()
        context["active_state"] = self.request.GET.get("state", "")
        context["state_labels"] = self.state_labels
        context["state_classes"] = self.state_classes
        return context


class TenantDetailView(ConsoleBypassMixin, PlatformPermissionMixin, TemplateView):
    template_name = "platform/tenant_detail.html"
    permission_required = "tenants.view_tenant"
    active_menu = "platform_tenants"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        tenant = get_object_or_404(Tenant.objects.select_related("plan"), pk=self.kwargs["pk"])
        User = get_user_model()
        with bypass_tenant():
            invoices = list(
                PlatformInvoice.all_objects.filter(tenant=tenant)
                .select_related("plan")
                .prefetch_related("payments")[:12]
            )
            events = list(SubscriptionEvent.all_objects.filter(tenant=tenant).select_related("actor")[:15])
            impersonations = list(
                ImpersonationSession.all_objects.filter(tenant=tenant).select_related("actor")[:5]
            )
            tickets = list(SupportTicket.all_objects.filter(tenant=tenant)[:5])

        context.update(
            {
                "tenant": tenant,
                "page_title": tenant.name,
                "breadcrumbs": [
                    {"label": "Hospitals", "url": reverse("platform:tenant_list")},
                    {"label": tenant.name},
                ],
                "usage": usage_for(tenant),
                "invoices": invoices,
                "outstanding": [i for i in invoices if not i.is_settled and i.status != InvoiceStatus.VOID],
                "events": events,
                "impersonations": impersonations,
                "tickets": tickets,
                "domains": tenant.domains.all(),
                "staff_count": User.objects.filter(tenant=tenant, is_active=True).count(),
                "modules": [(key, label, tenant.can(key)) for key, (label, _d) in MODULES.items()],
                "suspend_form": SuspendForm(),
                "reactivate_form": ReactivateForm(),
                "plan_form": ChangePlanForm(initial={"plan": tenant.plan}),
                "extend_form": ExtendForm(),
                "impersonate_form": ImpersonateForm(),
                "domain_form": DomainForm(tenant=tenant),
            }
        )
        return context


class TenantCreateView(PlatformPermissionMixin, FormView):
    template_name = "platform/tenant_form.html"
    permission_required = "tenants.add_tenant"
    form_class = TenantForm
    page_title = "New hospital"
    active_menu = "platform_tenants"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["is_create"] = True
        context["breadcrumbs"] = [
            {"label": "Hospitals", "url": reverse("platform:tenant_list")},
            {"label": "New"},
        ]
        return context

    def form_valid(self, form):
        data = form.cleaned_data
        try:
            tenant, admin = provision_hospital(
                name=data["name"],
                slug=data["slug"],
                admin_email=data["email"],
                admin_password=data.get("admin_password") or None,
                phone=data.get("phone", ""),
                address=data.get("address", ""),
                plan=data.get("plan"),
                actor=self.request.user,
            )
        except (SlugUnavailable, ValueError) as exc:
            form.add_error(None, str(exc))
            return self.form_invalid(form)

        if data.get("admin_password"):
            note = _("%(name)s is ready. Its administrator signs in as %(email)s with the password you set.")
        else:
            note = _(
                "%(name)s is ready. Send %(email)s a password-reset link, or use Set a sign-in password."
            )
        messages.success(self.request, note % {"name": tenant.name, "email": admin.email})
        return redirect("platform:tenant_detail", pk=tenant.pk)


class TenantUpdateView(PlatformPermissionMixin, UpdateView):
    template_name = "platform/tenant_form.html"
    permission_required = "tenants.change_tenant"
    form_class = TenantForm
    model = Tenant
    page_title = "Edit hospital"
    active_menu = "platform_tenants"

    def get_success_url(self):
        return reverse("platform:tenant_detail", args=[self.object.pk])

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, _("Saved."))
        return response


# ------------------------------------------------------------------ state actions
class _TenantActionView(PlatformPermissionMixin, FormView):
    """Shared plumbing: load the hospital, run the service, go back to its page."""

    permission_required = "tenants.change_tenant"
    template_name = "platform/tenant_action.html"
    action_title = ""
    active_menu = "platform_tenants"

    def dispatch(self, request, *args, **kwargs):
        self.tenant = get_object_or_404(Tenant, pk=kwargs["pk"])
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["tenant"] = self.tenant
        context["page_title"] = f"{self.action_title}: {self.tenant.name}"
        context["action_title"] = self.action_title
        context["breadcrumbs"] = [
            {"label": "Hospitals", "url": reverse("platform:tenant_list")},
            {"label": self.tenant.name, "url": reverse("platform:tenant_detail", args=[self.tenant.pk])},
            {"label": self.action_title},
        ]
        return context

    def get_success_url(self):
        return reverse("platform:tenant_detail", args=[self.tenant.pk])


class TenantSuspendView(_TenantActionView):
    form_class = SuspendForm
    action_title = "Suspend"

    def form_valid(self, form):
        billing.suspend(self.tenant, form.cleaned_data["reason"], actor=self.request.user)
        messages.warning(self.request, _("%s is suspended.") % self.tenant.name)
        return redirect(self.get_success_url())


class TenantReactivateView(_TenantActionView):
    form_class = ReactivateForm
    action_title = "Reactivate"

    def form_valid(self, form):
        billing.reactivate(self.tenant, actor=self.request.user, note=form.cleaned_data.get("note", ""))
        messages.success(self.request, _("%s is active again.") % self.tenant.name)
        return redirect(self.get_success_url())


class TenantPlanView(_TenantActionView):
    form_class = ChangePlanForm
    action_title = "Change plan"

    def form_valid(self, form):
        billing.change_plan(
            self.tenant,
            form.cleaned_data["plan"],
            actor=self.request.user,
            note=form.cleaned_data.get("note", ""),
        )
        messages.success(self.request, _("Plan changed."))
        return redirect(self.get_success_url())


class TenantExtendView(_TenantActionView):
    form_class = ExtendForm
    action_title = "Extend access"

    def form_valid(self, form):
        billing.extend_access(
            self.tenant,
            days=form.cleaned_data.get("days"),
            until=form.cleaned_data.get("until"),
            actor=self.request.user,
            note=form.cleaned_data.get("note", ""),
        )
        messages.success(self.request, _("Paid until %s.") % self.tenant.paid_until.strftime("%d %b %Y"))
        return redirect(self.get_success_url())


class TenantPasswordView(_TenantActionView):
    """Set a hospital account's password, for when email cannot carry a reset link."""

    form_class = SetPasswordForm
    permission_required = "accounts.change_user"
    action_title = "Set a sign-in password"

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tenant": self.tenant}

    def form_valid(self, form):
        user = form.cleaned_data["user"]
        with tenant_context(self.tenant):
            user.set_password(form.cleaned_data["password"])
            user.save(update_fields=["password"])
        messages.success(
            self.request,
            _("%(email)s can now sign in with the new password. Tell them yourself; nothing was sent.")
            % {"email": user.email},
        )
        return redirect(self.get_success_url())


class TenantFeaturesView(_TenantActionView):
    form_class = FeatureOverrideForm
    action_title = "Modules"
    template_name = "platform/tenant_features.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["tenant"] = self.tenant
        return kwargs

    def form_valid(self, form):
        changed = 0
        for key, value in form.overrides().items():
            current = (self.tenant.feature_overrides or {}).get(key)
            if current != value:
                billing.set_feature_override(self.tenant, key, value, actor=self.request.user)
                changed += 1
        messages.success(self.request, _("%d module(s) updated.") % changed if changed else _("No change."))
        return redirect(self.get_success_url())


@require_POST
def tenant_cancel(request, pk):
    _require(request, "tenants.change_tenant")
    tenant = get_object_or_404(Tenant, pk=pk)
    billing.cancel(tenant, reason=request.POST.get("reason", ""), actor=request.user)
    messages.warning(request, _("%s is cancelled.") % tenant.name)
    return redirect("platform:tenant_detail", pk=pk)


@require_POST
def tenant_add_domain(request, pk):
    _require(request, "tenants.change_tenant")
    tenant = get_object_or_404(Tenant, pk=pk)
    form = DomainForm(request.POST, tenant=tenant)
    if form.is_valid():
        domain = form.save(commit=False)
        domain.tenant = tenant
        try:
            domain.save()
            messages.success(request, _("%s now points at this hospital.") % domain.hostname)
        except IntegrityError:
            messages.error(request, _("That hostname is already taken."))
    else:
        messages.error(request, form.errors.as_text())
    return redirect("platform:tenant_detail", pk=pk)


# ============================================================================= billing
class TenantInvoiceCreateView(_TenantActionView):
    form_class = InvoiceForm
    action_title = "New invoice"
    permission_required = "subscriptions.add_platforminvoice"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["tenant"] = self.tenant
        return kwargs

    def get_initial(self):
        from datetime import timedelta

        initial = super().get_initial()
        start = self.tenant.paid_until or timezone.localdate()
        initial["period_start"] = start
        if self.tenant.plan:
            initial["period_end"] = start + timedelta(days=self.tenant.plan.period_days)
        return initial

    def form_valid(self, form):
        data = form.cleaned_data
        invoice = billing.issue_invoice(
            self.tenant,
            plan=data["plan"],
            period_start=data["period_start"],
            period_end=data["period_end"],
            amount=data["amount"],
            discount=data.get("discount") or 0,
            tax=data.get("tax") or 0,
            due_in_days=data["due_in_days"],
            status=data["status"],
            note=data.get("note", ""),
            actor=self.request.user,
        )
        messages.success(self.request, _("Invoice %s created.") % invoice.number)
        return redirect("platform:invoice_detail", pk=invoice.pk)


class InvoiceTable(PlatformDataTableView):
    model = PlatformInvoice
    permission_required = "subscriptions.view_platforminvoice"
    export_filename = "subscription-invoices"
    default_order = ("-issued_on",)
    columns = [
        DataTableColumn("number", title="Invoice"),
        DataTableColumn("hospital", field="tenant__name", title="Hospital"),
        DataTableColumn("plan", field="plan__name", title="Plan"),
        DataTableColumn("issued_on", title="Issued"),
        DataTableColumn("due_on", title="Due"),
        DataTableColumn("total", searchable=False, orderable=False, render=lambda o, v: str(o.total)),
        DataTableColumn("balance", searchable=False, orderable=False, render=lambda o, v: str(o.balance)),
        DataTableColumn("status", title="Status", render=lambda o, v: o.get_status_display()),
        DataTableColumn(
            "actions",
            searchable=False,
            orderable=False,
            title="",
            render=lambda o, v: reverse("platform:invoice_detail", args=[o.pk]),
        ),
    ]

    def get_base_queryset(self):
        return PlatformInvoice.all_objects.select_related("tenant", "plan").prefetch_related("payments")

    def filter_queryset(self, queryset):
        status = self.request.GET.get("status")
        return queryset.filter(status=status) if status else queryset


class InvoiceListView(ConsoleBypassMixin, PlatformPermissionMixin, TemplateView):
    template_name = "platform/invoice_list.html"
    permission_required = "subscriptions.view_platforminvoice"
    page_title = "Subscription invoices"
    active_menu = "platform_invoices"
    breadcrumbs = [{"label": "Invoices"}]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["statuses"] = InvoiceStatus.choices
        context["active_status"] = self.request.GET.get("status", "")
        context["receivables"] = metrics.receivables()
        return context


class InvoiceDetailView(ConsoleBypassMixin, PlatformPermissionMixin, TemplateView):
    template_name = "platform/invoice_detail.html"
    permission_required = "subscriptions.view_platforminvoice"
    active_menu = "platform_invoices"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        with bypass_tenant():
            invoice = get_object_or_404(
                PlatformInvoice.all_objects.select_related("tenant", "plan").prefetch_related(
                    "payments__recorded_by"
                ),
                pk=self.kwargs["pk"],
            )
            context["payments"] = list(invoice.payments.all())
        context["invoice"] = invoice
        context["page_title"] = f"Invoice {invoice.number}"
        context["breadcrumbs"] = [
            {"label": "Invoices", "url": reverse("platform:invoice_list")},
            {"label": invoice.number},
        ]
        context.setdefault("payment_form", PaymentForm(invoice=invoice))
        return context


class InvoicePaymentView(ConsoleBypassMixin, PlatformPermissionMixin, FormView):
    permission_required = "subscriptions.add_platformpayment"
    template_name = "platform/invoice_detail.html"
    form_class = PaymentForm

    def dispatch(self, request, *args, **kwargs):
        with bypass_tenant():
            self.invoice = get_object_or_404(
                PlatformInvoice.all_objects.select_related("tenant").prefetch_related("payments"),
                pk=kwargs["pk"],
            )
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        """The payment form lives on the invoice page; a bare GET here has no page."""
        return redirect("platform:invoice_detail", pk=self.invoice.pk)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["invoice"] = self.invoice
        return kwargs

    def form_valid(self, form):
        billing.record_payment(
            self.invoice,
            amount=form.cleaned_data["amount"],
            method=form.cleaned_data["method"],
            paid_on=form.cleaned_data["paid_on"],
            reference=form.cleaned_data.get("reference", ""),
            note=form.cleaned_data.get("note", ""),
            actor=self.request.user,
        )
        messages.success(self.request, _("Payment recorded."))
        return redirect("platform:invoice_detail", pk=self.invoice.pk)

    def form_invalid(self, form):
        for error in form.errors.values():
            messages.error(self.request, error.as_text())
        return redirect("platform:invoice_detail", pk=self.invoice.pk)


@require_POST
def invoice_void(request, pk):
    _require(request, "subscriptions.change_platforminvoice")
    with bypass_tenant():
        invoice = get_object_or_404(PlatformInvoice.all_objects.select_related("tenant"), pk=pk)
        if invoice.payments.exists():
            messages.error(request, _("This invoice has payments against it; refund them first."))
            return redirect("platform:invoice_detail", pk=pk)
        with tenant_context(invoice.tenant):
            invoice.status = InvoiceStatus.VOID
            invoice.save(update_fields=["status", "updated_at"])
    messages.success(request, _("Invoice voided."))
    return redirect("platform:invoice_detail", pk=pk)


# =============================================================================== plans
class PlanListView(PlatformPermissionMixin, TemplateView):
    template_name = "platform/plan_list.html"
    permission_required = "subscriptions.view_plan"
    page_title = "Plans"
    active_menu = "platform_plans"
    breadcrumbs = [{"label": "Plans"}]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["plans"] = Plan.objects.all()
        context["spread"] = metrics.plan_spread()
        context["all_modules"] = MODULES
        return context


class PlanCreateView(PlatformPermissionMixin, CreateView):
    template_name = "platform/plan_form.html"
    permission_required = "subscriptions.add_plan"
    form_class = PlanForm
    model = Plan
    success_url = reverse_lazy("platform:plan_list")
    page_title = "New plan"
    active_menu = "platform_plans"
    breadcrumbs = [{"label": "Plans"}, {"label": "New"}]


class PlanUpdateView(PlatformPermissionMixin, UpdateView):
    template_name = "platform/plan_form.html"
    permission_required = "subscriptions.change_plan"
    form_class = PlanForm
    model = Plan
    success_url = reverse_lazy("platform:plan_list")
    page_title = "Edit plan"
    active_menu = "platform_plans"


# ======================================================================= announcements
class AnnouncementListView(PlatformPermissionMixin, TemplateView):
    template_name = "platform/announcement_list.html"
    permission_required = "platform.view_announcement"
    page_title = "Announcements"
    active_menu = "platform_announcements"
    breadcrumbs = [{"label": "Announcements"}]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["announcements"] = Announcement.objects.prefetch_related("tenants")
        return context


class AnnouncementCreateView(PlatformPermissionMixin, CreateView):
    template_name = "platform/announcement_form.html"
    permission_required = "platform.add_announcement"
    form_class = AnnouncementForm
    model = Announcement
    success_url = reverse_lazy("platform:announcement_list")
    page_title = "New announcement"
    active_menu = "platform_announcements"

    def form_valid(self, form):
        form.instance.created_by = self.request.user
        return super().form_valid(form)


class AnnouncementUpdateView(PlatformPermissionMixin, UpdateView):
    template_name = "platform/announcement_form.html"
    permission_required = "platform.change_announcement"
    form_class = AnnouncementForm
    model = Announcement
    success_url = reverse_lazy("platform:announcement_list")
    page_title = "Edit announcement"
    active_menu = "platform_announcements"


class AnnouncementDeleteView(PlatformPermissionMixin, DeleteView):
    template_name = "platform/confirm_delete.html"
    permission_required = "platform.delete_announcement"
    model = Announcement
    success_url = reverse_lazy("platform:announcement_list")
    page_title = "Delete announcement"
    active_menu = "platform_announcements"


# ============================================================================= support
class TicketTable(PlatformDataTableView):
    model = SupportTicket
    permission_required = "platform.view_supportticket"
    export_filename = "support-tickets"
    default_order = ("-created_at",)
    columns = [
        DataTableColumn("reference", title="Ref"),
        DataTableColumn("hospital", field="tenant__name", title="Hospital"),
        DataTableColumn("subject", title="Subject"),
        DataTableColumn("priority", title="Priority", render=lambda o, v: o.get_priority_display()),
        DataTableColumn("status", title="Status", render=lambda o, v: o.get_status_display()),
        DataTableColumn("assigned", field="assigned_to__full_name", title="Assigned"),
        DataTableColumn(
            "opened",
            field="created_at",
            title="Opened",
            render=lambda o, v: timezone.localtime(o.created_at).strftime("%d %b %Y"),
        ),
        DataTableColumn(
            "actions",
            searchable=False,
            orderable=False,
            title="",
            render=lambda o, v: reverse("platform:ticket_detail", args=[o.pk]),
        ),
    ]

    def get_base_queryset(self):
        return SupportTicket.all_objects.select_related("tenant", "assigned_to")

    def filter_queryset(self, queryset):
        status = self.request.GET.get("status")
        if status == "open":
            return queryset.filter(status__in=[TicketStatus.OPEN, TicketStatus.WAITING])
        return queryset.filter(status=status) if status else queryset


class TicketListView(PlatformPermissionMixin, TemplateView):
    template_name = "platform/ticket_list.html"
    permission_required = "platform.view_supportticket"
    page_title = "Support inbox"
    active_menu = "platform_tickets"
    breadcrumbs = [{"label": "Support"}]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["statuses"] = TicketStatus.choices
        context["active_status"] = self.request.GET.get("status", "open")
        return context


class TicketDetailView(ConsoleBypassMixin, PlatformPermissionMixin, TemplateView):
    template_name = "platform/ticket_detail.html"
    permission_required = "platform.view_supportticket"
    active_menu = "platform_tickets"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        with bypass_tenant():
            ticket = get_object_or_404(
                SupportTicket.all_objects.select_related("tenant", "opened_by", "assigned_to"),
                pk=self.kwargs["pk"],
            )
            context["thread"] = list(ticket.messages.select_related("author"))
        context["ticket"] = ticket
        context["page_title"] = f"{ticket.reference} {ticket.subject}"
        context["breadcrumbs"] = [
            {"label": "Support", "url": reverse("platform:ticket_list")},
            {"label": ticket.reference},
        ]
        context.setdefault("reply_form", TicketReplyForm(ticket=ticket))
        context.setdefault("assign_form", TicketAssignForm(instance=ticket))
        return context


@require_POST
def ticket_reply(request, pk):
    _require(request, "platform.change_supportticket")
    with bypass_tenant():
        ticket = get_object_or_404(SupportTicket.all_objects.select_related("tenant"), pk=pk)
    form = TicketReplyForm(request.POST, ticket=ticket)
    if form.is_valid():
        with tenant_context(ticket.tenant):
            TicketMessage.objects.create(
                tenant=ticket.tenant,
                ticket=ticket,
                author=request.user,
                body=form.cleaned_data["body"],
                from_platform=True,
                is_internal=form.cleaned_data.get("is_internal", False),
            )
            new_status = form.cleaned_data.get("status")
            if new_status and new_status != ticket.status:
                ticket.status = new_status
                if new_status in {TicketStatus.RESOLVED, TicketStatus.CLOSED}:
                    ticket.closed_at = timezone.now()
                ticket.save(update_fields=["status", "closed_at", "updated_at"])
        messages.success(request, _("Reply sent."))
    else:
        messages.error(request, _("Write something first."))
    return redirect("platform:ticket_detail", pk=pk)


@require_POST
def ticket_assign(request, pk):
    _require(request, "platform.change_supportticket")
    with bypass_tenant():
        ticket = get_object_or_404(SupportTicket.all_objects.select_related("tenant"), pk=pk)
        form = TicketAssignForm(request.POST, instance=ticket)
        if form.is_valid():
            with tenant_context(ticket.tenant):
                form.save()
            messages.success(request, _("Ticket updated."))
        else:
            messages.error(request, form.errors.as_text())
    return redirect("platform:ticket_detail", pk=pk)


# ======================================================================= impersonation
class ImpersonateStartView(PlatformPermissionMixin, FormView):
    """ "View as" -- look at a hospital exactly as its own staff see it."""

    template_name = "platform/impersonate.html"
    permission_required = "platform.add_impersonationsession"
    form_class = ImpersonateForm
    active_menu = "platform_tenants"

    def dispatch(self, request, *args, **kwargs):
        self.tenant = get_object_or_404(Tenant, pk=kwargs["pk"])
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["tenant"] = self.tenant
        context["page_title"] = f"View {self.tenant.name}"
        return context

    def form_valid(self, form):
        with tenant_context(self.tenant):
            log = ImpersonationSession.objects.create(
                tenant=self.tenant,
                actor=self.request.user,
                reason=form.cleaned_data["reason"],
                ip_address=_client_ip(self.request),
                user_agent=self.request.META.get("HTTP_USER_AGENT", "")[:300],
            )
        self.request.session[SESSION_TENANT_KEY] = self.tenant.pk
        self.request.session[SESSION_LOG_KEY] = log.pk
        messages.info(
            self.request,
            _("You are viewing %s. Nothing you do here can change their records.") % self.tenant.name,
        )
        return redirect("core:dashboard")


@require_POST
def impersonate_stop(request):
    """Ends the session and closes the audit record. POST-only, so a link cannot end it."""
    tenant_id = request.session.pop(SESSION_TENANT_KEY, None)
    log_id = request.session.pop(SESSION_LOG_KEY, None)
    if log_id:
        with bypass_tenant():
            log = ImpersonationSession.all_objects.filter(pk=log_id, ended_at__isnull=True).first()
            if log is not None:
                with tenant_context(log.tenant):
                    log.ended_at = timezone.now()
                    log.save(update_fields=["ended_at", "updated_at"])
    messages.success(request, _("Stopped viewing."))
    if tenant_id:
        return redirect("platform:tenant_detail", pk=tenant_id)
    return redirect("platform:home")


class ImpersonationLogView(ConsoleBypassMixin, PlatformPermissionMixin, TemplateView):
    template_name = "platform/impersonation_log.html"
    permission_required = "platform.view_impersonationsession"
    page_title = "Who viewed what"
    active_menu = "platform_audit"
    breadcrumbs = [{"label": "View-as log"}]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        with bypass_tenant():
            context["sessions"] = list(
                ImpersonationSession.all_objects.select_related("tenant", "actor")[:200]
            )
        return context


# =============================================================================== usage
class UsageView(PlatformPermissionMixin, TemplateView):
    template_name = "platform/usage.html"
    permission_required = "tenants.view_tenant"
    page_title = "Usage against plan"
    active_menu = "platform_usage"
    breadcrumbs = [{"label": "Usage"}]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rows = [
            {"tenant": tenant, "usage": usage_for(tenant)} for tenant in Tenant.objects.select_related("plan")
        ]
        context["rows"] = rows
        context["over_limit"] = [r for r in rows if any(c["over"] for c in r["usage"])]
        return context


# ============================================================================= signups
class SignupListView(PlatformPermissionMixin, TemplateView):
    template_name = "platform/signup_list.html"
    permission_required = "public.view_signuprequest"
    page_title = "Signups & demo requests"
    active_menu = "platform_signups"
    breadcrumbs = [{"label": "Signups"}]

    def get_context_data(self, **kwargs):
        from apps.public.models import DemoRequest, SignupRequest

        context = super().get_context_data(**kwargs)
        context["signups"] = SignupRequest.objects.select_related("plan", "tenant")[:200]
        context["demos"] = DemoRequest.objects.filter(is_handled=False)[:50]
        return context


@require_POST
def demo_mark_handled(request, pk):
    from apps.public.models import DemoRequest

    _require(request, "public.change_demorequest")
    demo = get_object_or_404(DemoRequest, pk=pk)
    demo.is_handled = True
    demo.save(update_fields=["is_handled", "updated_at"])
    messages.success(request, _("Marked as handled."))
    return redirect("platform:signup_list")


def chart_data(request):
    """Feeds the console's charts without re-rendering the page."""
    if not request.user.is_authenticated or not getattr(request.user, "is_platform_staff", False):
        raise Http404
    snapshot = metrics.dashboard_snapshot()
    return JsonResponse(
        {
            "signups": {"labels": list(snapshot["signups"]), "values": list(snapshot["signups"].values())},
            "revenue": {
                "labels": list(snapshot["revenue"]),
                "values": [float(v) for v in snapshot["revenue"].values()],
            },
            "states": snapshot["states"],
            "plans": snapshot["plans"],
        }
    )


# ============================================================================= licence
class LicenceView(PlatformPermissionMixin, FormView):
    """The copy's licence: what is in force, what it allows against what is used, and a
    place to paste a new key. Installing needs `licensing.add_installedlicence` too."""

    template_name = "platform/licence.html"
    permission_required = "licensing.view_installedlicence"
    form_class = InstallForm
    page_title = "Licence"
    active_menu = "platform_licence"
    breadcrumbs = [{"label": "Licence"}]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        current = licensing.status()
        if current.state == licensing.OFF:
            # Not enforced here, but whoever opens this page wants to know what a key says.
            current = licensing.evaluate(*licensing._key_in_force())
            context["not_required"] = True
        licence = current.licence
        used = licensing.counts()
        context.update(
            status=current,
            licence=licence,
            badge={
                licensing.ACTIVE: "badge-success",
                licensing.ENDING: "badge-info",
                licensing.GRACE: "badge-warning",
            }.get(current.state, "badge-danger"),
            limits=[
                {
                    "label": label,
                    "used": used[name],
                    "limit": licence.limit(name) if licence else 0,
                    "over": bool(licence and licence.limit(name) and used[name] > licence.limit(name)),
                }
                for name, label in (
                    ("hospitals", _("Hospitals")),
                    ("branches", _("Branches")),
                    ("users", _("Staff accounts")),
                )
            ],
            modules=[
                (label, licence is None or licence.allows_module(key)) for key, (label, _d) in MODULES.items()
            ],
            history=InstalledLicence.objects.select_related("installed_by")[:10],
            can_install=self.request.user.has_perm("licensing.add_installedlicence"),
            from_setting=current.source == "setting",
        )
        return context

    def form_valid(self, form):
        if not self.request.user.has_perm("licensing.add_installedlicence"):
            raise PermissionDenied
        licence = form.licence
        InstalledLicence.objects.create(
            key=form.cleaned_data["key"],
            licensee=licence.licensee,
            expires=licence.expires,
            installed_by=self.request.user,
        )
        licensing.forget()
        messages.success(
            self.request,
            _("Licence installed: %(name)s, until %(date)s.")
            % {"name": licence.licensee, "date": licence.expires.strftime("%d %b %Y")},
        )
        return redirect("platform:licence")


class PlatformIdentityView(PlatformPermissionMixin, UpdateView):
    """The system's own name and logo, on the sign-in page and the console."""

    template_name = "platform/identity.html"
    permission_required = "platform.change_platformidentity"
    form_class = PlatformIdentityForm
    page_title = "System name & logo"
    active_menu = "platform_identity"
    success_url = reverse_lazy("platform:identity")

    def get_object(self, queryset=None):
        return PlatformIdentity.objects.order_by("pk").first() or PlatformIdentity(
            site_name=getattr(settings, "PLATFORM_SITE_NAME", "Hospital Management System")
        )

    def form_valid(self, form):
        form.instance.updated_by = self.request.user
        response = super().form_valid(form)
        messages.success(self.request, _("Saved. The sign-in page and this console now use it."))
        return response


class AppDownloadsView(PlatformPermissionMixin, TemplateView):
    """The apps every hospital's people can download from **Get the app**."""

    template_name = "platform/app_downloads.html"
    permission_required = "platform.change_appdownload"
    page_title = "Apps to download"
    active_menu = "platform_apps"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rows = {row.kind: row for row in AppDownload.objects.all()}
        context["apps"] = [
            {"kind": kind, "label": label, "row": rows.get(kind)} for kind, label in AppKind.choices
        ]
        return context


class AppDownloadEditView(PlatformPermissionMixin, UpdateView):
    template_name = "platform/app_download_form.html"
    permission_required = "platform.change_appdownload"
    form_class = AppDownloadForm
    active_menu = "platform_apps"
    success_url = reverse_lazy("platform:apps")

    def get_object(self, queryset=None):
        kind = self.kwargs["kind"]
        if kind not in AppKind.values:
            raise Http404
        return AppDownload.objects.filter(kind=kind).first() or AppDownload(kind=kind)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = self.object.get_kind_display()
        return context

    def form_valid(self, form):
        form.instance.updated_by = self.request.user
        response = super().form_valid(form)
        messages.success(self.request, _("Saved. Every hospital's Get the app page offers it now."))
        return response
