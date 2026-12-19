"""What the hospital sees of the portal."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.pages import EditPage, ListPage, SectionMixin, badge_column, open_column, say
from apps.core.throttle import forget
from apps.patients.models import Patient

from . import accounts, gateways, paying
from .forms import InviteForm, SettingForm
from .models import OnlinePayment, PayState, PortalAccount, PortalLink
from .views import is_sold


class OnlineMixin(SectionMixin):
    section = (_("Portal accounts"), "online:accounts")
    section_permission = "portal.view_portalaccount"


class AccountTable(ServerSideDataTableView):
    model = PortalAccount
    permission_required = "portal.view_portalaccount"
    export_filename = "portal-accounts"
    columns = [
        DataTableColumn("full_name", title=_("Name")),
        DataTableColumn("phone", title=_("Phone")),
        DataTableColumn("email", title=_("Email")),
        DataTableColumn(
            "links",
            title=_("Sees the records of"),
            orderable=False,
            searchable=False,
            render=lambda row, _v: ", ".join(link.patient.full_name for link in row.links.all()),
        ),
        DataTableColumn("last_seen", title=_("Last signed in"), searchable=False),
        open_column("online:account"),
    ]

    def get_base_queryset(self):
        rows = super().get_base_queryset().prefetch_related("links__patient")
        show = self.request.GET.get("show")
        return rows.filter(is_active=False) if show == "stopped" else rows


class AccountListView(OnlineMixin, ListPage):
    permission_required = "portal.view_portalaccount"
    table = AccountTable
    data_url = "online:accounts_data"
    page_title = _("Portal accounts")
    active_menu = "portal_accounts"
    filters = (("", _("All")), ("stopped", _("Stopped")))

    def page(self, template, context, status=200):
        return super().page(template, {**context, "breadcrumbs": [{"label": self.page_title}]}, status)


class AccountView(OnlineMixin, View):
    permission_required = "portal.view_portalaccount"
    active_menu = "portal_accounts"

    def find(self, pk):
        return get_object_or_404(PortalAccount, pk=pk)

    def get(self, request, pk):
        account = self.find(pk)
        return self.page(
            "portal/desk/account.html",
            {
                "row": account,
                "links": account.links.select_related("patient", "added_by"),
                "payments": account.payments.select_related("bill")[:20],
                "page_title": account.full_name,
            },
        )

    def post(self, request, pk):
        if not request.user.has_perm("portal.change_portalaccount"):
            raise PermissionDenied
        account, action = self.find(pk), request.POST.get("action")
        if action in ("stop", "start"):
            account.is_active = action == "start"
            account.save(update_fields=["is_active", "updated_at"])
            stopped = _("Stopped. They are signed out everywhere.")
            messages.success(request, _("They can sign in again.") if account.is_active else stopped)
        elif action == "unlock":
            account.wrong_tries, account.locked_until = 0, None
            account.save(update_fields=["wrong_tries", "locked_until", "updated_at"])
            for key in ("claim", "invite", "new"):
                forget(f"portal-{key}:{account.pk}")
            messages.success(request, _("They can try again."))
        elif action == "unlink":
            wanted = request.POST.get("link") or ""
            get_object_or_404(account.links, pk=int(wanted) if wanted.isdecimal() else 0).delete()
            messages.success(request, _("They no longer see those records."))
        else:
            raise Http404
        return redirect(request.path)


class PatientAccessView(SectionMixin, View):
    """Who sees this patient's records from home, and a code for somebody who should."""

    permission_required = ("patients.view_patient", "portal.view_portallink")
    section = (_("Patients"), "patients:list")
    section_permission = "patients.view_patient"
    active_menu = "patients"
    page_title = _("Online access")

    def get(self, request, pk):
        return self.respond(get_object_or_404(Patient, pk=pk))

    def respond(self, patient, status=200, **extra):
        setting = accounts.settings()
        context = {
            "patient": patient,
            "links": patient.portal_links.select_related("account", "added_by"),
            "form": InviteForm(**self.form_args()),
            "portal_open": setting.is_open and is_sold(self.request.tenant),
            "address": self.request.build_absolute_uri(
                reverse("portal:home", args=[self.request.tenant.slug])
            ),
            "can_give": self.request.user.has_perm("portal.add_portalinvite"),
            **extra,
        }
        return self.page("portal/desk/patient.html", context, status)

    def post(self, request, pk):
        patient, action = get_object_or_404(Patient, pk=pk), request.POST.get("action")
        if action == "unlink":
            if not request.user.has_perm("portal.change_portalaccount"):
                raise PermissionDenied
            wanted = request.POST.get("link") or ""
            link = get_object_or_404(PortalLink, pk=int(wanted) if wanted.isdecimal() else 0, patient=patient)
            link.delete()
            messages.success(request, _("They no longer see those records."))
            return redirect(request.path)
        if not request.user.has_perm("portal.add_portalinvite"):
            raise PermissionDenied
        form = InviteForm(request.POST, **self.form_args())
        if not form.is_valid():
            return self.respond(patient, 400, form=form)
        try:
            code = accounts.invite(patient, form.cleaned_data["relation"], actor=request.user)
        except accounts.PortalError as exc:
            say(request, exc)
            return self.respond(patient, 400, form=form)
        # Shown on this page and never again, so it is not a redirect.
        return self.respond(patient, code=code)


class PaymentTable(ServerSideDataTableView):
    model = OnlinePayment
    permission_required = "portal.view_onlinepayment"
    export_filename = "online-payments"
    columns = [
        DataTableColumn("created_at", title=_("Started"), searchable=False),
        DataTableColumn(
            "patient",
            title=_("Patient"),
            field="patient__full_name",
            render=lambda row, _v: row.patient.full_name,
        ),
        DataTableColumn(
            "bill", title=_("Bill"), field="bill__number", render=lambda row, _v: row.bill.number
        ),
        DataTableColumn("amount", title=_("Amount"), searchable=False),
        DataTableColumn("their_ref", title=_("The company's number")),
        badge_column("state"),
        open_column("online:payment"),
    ]

    def get_base_queryset(self):
        rows = super().get_base_queryset().select_related("patient", "bill")
        show = self.request.GET.get("show")
        return rows.filter(state=show) if show in PayState.values else rows


class PaymentListView(OnlineMixin, ListPage):
    permission_required = "portal.view_onlinepayment"
    table = PaymentTable
    data_url = "online:payments_data"
    page_title = _("Online payments")
    active_menu = "portal_payments"
    filters = (("", _("All")), *PayState.choices)


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class PaymentView(OnlineMixin, View):
    permission_required = "portal.view_onlinepayment"
    active_menu = "portal_payments"
    page_title = _("Online payment")
    crumb = (_("Online payments"), "online:payments")

    def find(self, pk):
        rows = OnlinePayment.objects.select_related("patient", "bill", "receipt", "account")
        return get_object_or_404(rows, pk=pk)

    def get(self, request, pk):
        return self.page("portal/desk/payment.html", {"row": self.find(pk)})

    def post(self, request, pk):
        if not request.user.has_perm("portal.change_onlinepayment"):
            raise PermissionDenied
        row, action = self.find(pk), request.POST.get("action")
        try:
            if action == "accept":
                paying.accept(row, actor=request.user)
                messages.success(request, _("Put on the bill."))
            elif action == "refuse":
                OnlinePayment.objects.filter(pk=row.pk, state=PayState.HELD).update(
                    state=PayState.FAILED, error=str(_("Looked at, and not accepted."))
                )
                messages.success(request, _("Marked as not paid."))
            else:
                row = paying.settle(row)
                messages.info(request, row.get_state_display())
        except gateways.PaymentError as exc:
            messages.error(request, str(exc))
        return redirect(request.path)


class SettingView(OnlineMixin, EditPage):
    permission_required = "portal.change_portalsetting"
    form_class = SettingForm
    template = "portal/desk/settings.html"
    active_menu = "portal_settings"
    page_title = _("Portal settings")

    def row(self):
        return accounts.settings()

    def extra(self):
        tenant, address = self.request.tenant, reverse("portal:home", args=[self.request.tenant.slug])
        sold = is_sold(tenant)
        return {
            "sold": sold,
            "is_open": sold and accounts.settings().is_open,
            "address": self.request.build_absolute_uri(address),
        }

    def after(self, made):
        return redirect(self.request.path)
