"""What a hospital sees about its own subscription.

These screens must stay reachable in every access state -- they are the way out of a
locked account -- so `apps.subscriptions.middleware` exempts this whole namespace.
"""

from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import DetailView, TemplateView

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardMixin, DashboardPermissionMixin, TenantRequiredMixin

from .models import InvoiceStatus, PlatformInvoice, SubscriptionEvent
from .states import AccessState
from .usage import usage_for


class BillingOverview(DashboardPermissionMixin, TemplateView):
    """Plan, state, what is used, what is owed.

    Permissioned: what the hospital pays, and what it owes, is commercial information
    its administrators deal with, not something every nurse needs on a sidebar. The
    locked screen below is open to everyone, because being told why you cannot work is
    different from reading the invoices.
    """

    permission_required = "subscriptions.view_platforminvoice"
    template_name = "subscriptions/overview.html"
    page_title = "Subscription"
    active_menu = "subscription"
    breadcrumbs = [{"label": "Subscription"}]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        tenant = self.request.tenant
        invoices = PlatformInvoice.objects.select_related("plan").prefetch_related("payments")
        context.update(
            {
                "tenant": tenant,
                "plan": tenant.plan,
                "usage": usage_for(tenant),
                "invoices": invoices[:10],
                "outstanding": [i for i in invoices if not i.is_settled and i.status != InvoiceStatus.VOID],
                "events": SubscriptionEvent.objects.select_related("actor")[:12],
                "modules": tenant.enabled_modules(),
            }
        )
        return context


class LockedView(LoginRequiredMixin, TenantRequiredMixin, TemplateView):
    """The wall a suspended or not-yet-activated hospital hits.

    Deliberately not a `DashboardMixin` page: the sidebar would offer links that the
    gate immediately bounces back here, which reads as a broken system rather than a
    clear message.
    """

    template_name = "subscriptions/locked.html"

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        # Somebody who is not locked has no business on this page.
        if request.user.is_authenticated and getattr(request, "tenant", None) is not None:
            if not request.tenant.is_locked:
                return redirect(reverse("subscription:overview"))
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        tenant = self.request.tenant
        context["tenant"] = tenant
        context["state"] = tenant.access_state
        context["is_pending"] = tenant.access_state == AccessState.PENDING
        return context


class InvoiceTable(ServerSideDataTableView):
    model = PlatformInvoice
    permission_required = "subscriptions.view_platforminvoice"
    export_filename = "subscription-invoices"
    default_order = ("-issued_on",)
    columns = [
        DataTableColumn("number", title="Invoice"),
        DataTableColumn("plan", field="plan__name", title="Plan"),
        DataTableColumn("period_start", title="From"),
        DataTableColumn("period_end", title="To"),
        DataTableColumn("due_on", title="Due"),
        DataTableColumn(
            "total", searchable=False, orderable=False, render=lambda o, v: f"{o.total}", title="Total"
        ),
        DataTableColumn(
            "balance", searchable=False, orderable=False, render=lambda o, v: f"{o.balance}", title="Balance"
        ),
        DataTableColumn("status", title="Status", render=lambda o, v: o.get_status_display()),
    ]

    def get_base_queryset(self):
        return PlatformInvoice.objects.select_related("plan").prefetch_related("payments")


class InvoiceDetail(DashboardMixin, DetailView):
    template_name = "subscriptions/invoice_detail.html"
    context_object_name = "invoice"
    page_title = "Invoice"
    active_menu = "subscription"

    def get_object(self, queryset=None):
        return get_object_or_404(
            PlatformInvoice.objects.select_related("plan", "tenant").prefetch_related("payments"),
            pk=self.kwargs["pk"],
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = f"Invoice {self.object.number}"
        context["breadcrumbs"] = [
            {"label": "Subscription", "url": reverse("subscription:overview")},
            {"label": self.object.number},
        ]
        return context
