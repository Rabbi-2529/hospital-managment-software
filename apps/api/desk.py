"""Where a hospital's administrator makes keys and webhooks."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.pages import ActionsView, EditPage, FormPage, ListPage, SectionMixin, badge_column, open_column
from apps.core.throttle import allow

from . import hooks, keys
from .forms import KeyForm, WebhookForm
from .models import ApiKey, ApiSession, Delivery, DeliveryState, Webhook


class KeysMixin(SectionMixin):
    section = (_("API keys"), "integrations:keys")
    section_permission = "api.view_apikey"
    active_menu = "api_keys"


class HooksMixin(SectionMixin):
    section = (_("Webhooks"), "integrations:webhooks")
    section_permission = "api.view_webhook"
    active_menu = "webhooks"


class FrontPage(ListPage):
    """The first page of its section, so it does not need itself in front of its own name."""

    template = "api/list.html"

    def page(self, template, context, status=200):
        return super().page(template, {**context, "breadcrumbs": [{"label": self.page_title}]}, status)

    def extra(self):
        return {"in_plan": self.request.tenant.can("api"), "docs_url": reverse("api:docs")}


# ------------------------------------------------------------------------- keys


class KeyTable(ServerSideDataTableView):
    model = ApiKey
    permission_required = "api.view_apikey"
    export_filename = "api-keys"
    columns = [
        DataTableColumn("name", title=_("For")),
        DataTableColumn("hint", title=_("Ends in"), render=lambda row, _v: f"...{row.hint}"),
        badge_column("state", orderable=False),
        DataTableColumn("last_used_at", title=_("Last used"), searchable=False),
        DataTableColumn("expires_on", title=_("Last day"), searchable=False),
        DataTableColumn("created_at", title=_("Made"), searchable=False),
        open_column("integrations:key"),
    ]

    def get_base_queryset(self):
        rows = super().get_base_queryset()
        return rows if self.request.GET.get("show") == "all" else rows.live()


class KeyListView(KeysMixin, FrontPage):
    permission_required = "api.view_apikey"
    table = KeyTable
    data_url = "integrations:keys_data"
    page_title = _("API keys")
    intro = _("A key lets another system, such as an accounts package or your website, use your records.")
    filters = (("", _("Working")), ("all", _("All")))
    add = (_("Make a key"), "integrations:key_add", "api.add_apikey")


class KeyAddView(KeysMixin, FormPage):
    permission_required = "api.add_apikey"
    form_class = KeyForm
    template = "api/form.html"
    page_title = _("Make a key")
    save_label = _("Make the key")
    done = ""

    def save(self, form):
        if not self.request.tenant.can("api"):
            raise ValidationError(_("Your plan does not include the API."))
        return keys.make_key(tenant=self.request.tenant, actor=self.request.user, **form.cleaned_data)

    def after(self, made):
        key, secret = made
        response = self.page("api/key.html", {"key": key, "secret": secret, "page_title": key.name})
        response["Cache-Control"] = "no-store"
        return response


class KeyView(KeysMixin, ActionsView):
    permission_required = "api.view_apikey"
    template = "api/key.html"
    ACTIONS = {"stop": ("api.change_apikey", None, _("The key is switched off."))}

    def find(self, pk):
        return get_object_or_404(ApiKey.objects.select_related("created_by", "revoked_by"), pk=pk)

    def context(self, key):
        return {"key": key, "page_title": key.name}

    def do_stop(self, key, _data):
        keys.switch_off(key, actor=self.request.user)


# ------------------------------------------------------------------ apps signed in


class SessionTable(ServerSideDataTableView):
    model = ApiSession
    permission_required = "api.view_apisession"
    export_filename = "apps-signed-in"
    columns = [
        DataTableColumn(
            "user", title=_("Who"), field="user__full_name", render=lambda row, _v: row.user.full_name
        ),
        DataTableColumn("device", title=_("App")),
        DataTableColumn("address", title=_("From")),
        DataTableColumn("last_used_at", title=_("Last used"), searchable=False),
        DataTableColumn("created_at", title=_("Signed in"), searchable=False),
        open_column("integrations:session"),
    ]

    def get_base_queryset(self):
        return super().get_base_queryset().filter(revoked_at=None).select_related("user")


class SessionListView(KeysMixin, ListPage):
    permission_required = "api.view_apisession"
    active_menu = "api_sessions"
    table = SessionTable
    data_url = "integrations:sessions_data"
    page_title = _("Apps signed in")
    intro = _("Staff who are signed in from a mobile app, and not from this website.")


class SessionView(KeysMixin, ActionsView):
    permission_required = "api.view_apisession"
    active_menu = "api_sessions"
    template = "api/session.html"
    crumb = (_("Apps signed in"), "integrations:sessions")
    ACTIONS = {"stop": ("api.change_apisession", None, _("That app is signed out."))}

    def find(self, pk):
        return get_object_or_404(ApiSession.objects.select_related("user"), pk=pk)

    def context(self, session):
        return {"session": session, "page_title": session.user.full_name}

    def do_stop(self, session, _data):
        keys.sign_out(session)
        return redirect("integrations:sessions")


# --------------------------------------------------------------------- webhooks


class WebhookTable(ServerSideDataTableView):
    model = Webhook
    permission_required = "api.view_webhook"
    export_filename = "webhooks"
    columns = [
        DataTableColumn("name", title=_("For")),
        DataTableColumn("url", title=_("Address")),
        badge_column("state", orderable=False),
        open_column("integrations:webhook"),
    ]


class WebhookListView(HooksMixin, FrontPage):
    permission_required = "api.view_webhook"
    table = WebhookTable
    data_url = "integrations:webhooks_data"
    page_title = _("Webhooks")
    intro = _(
        "A webhook tells another system as soon as something happens. It says what happened and where to "
        "read it, and nothing about the patient: reading it takes an API key."
    )
    add = (_("Add a webhook"), "integrations:webhook_add", "api.add_webhook")


class WebhookAddView(HooksMixin, FormPage):
    permission_required = "api.add_webhook"
    form_class = WebhookForm
    template = "api/form.html"
    page_title = _("Add a webhook")
    done = _("Added. Give the other system the secret below, then send it a test.")

    def save(self, form):
        if not self.request.tenant.can("api"):
            raise ValidationError(_("Your plan does not include the API."))
        return form.save()


class WebhookEditView(HooksMixin, EditPage):
    permission_required = "api.change_webhook"
    form_class = WebhookForm
    template = "api/form.html"
    page_title = _("Change the webhook")

    def row(self):
        return get_object_or_404(Webhook, pk=self.kwargs["pk"])


class WebhookView(HooksMixin, ActionsView):
    permission_required = "api.view_webhook"
    template = "api/webhook.html"
    ACTIONS = {
        "test": ("api.change_webhook", None, ""),
        "again": ("api.change_webhook", None, ""),
        "secret": ("api.change_webhook", None, _("There is a new secret. The old one no longer signs.")),
        "remove": ("api.delete_webhook", None, _("The webhook is gone.")),
    }

    def find(self, pk):
        return get_object_or_404(Webhook, pk=pk)

    def context(self, hook):
        # The secret is for whoever connects the two systems, not for everybody who may look.
        return {
            "hook": hook,
            "page_title": hook.name,
            "shows_secret": self.request.user.has_perm("api.change_webhook"),
            "deliveries": hook.deliveries.all()[:50],
            "waiting": hook.deliveries.filter(state=DeliveryState.WAITING).count(),
        }

    def _say(self, delivery):
        if delivery.state == DeliveryState.DONE:
            messages.success(self.request, _("It answered %(status)s.") % {"status": delivery.status})
        else:
            messages.error(self.request, delivery.error or _("It did not go."))

    def _slowly(self):
        """Each of these keeps this page waiting on somebody else's server."""
        if allow(f"webhook-try:{self.request.tenant.pk}", times=20, seconds=600):
            return True
        messages.error(self.request, _("That is enough tries for now. Wait ten minutes."))
        return False

    def do_test(self, hook, _data):
        if self._slowly():
            self._say(hooks.ping(hook))

    def do_again(self, hook, data):
        number = data.get("delivery") or ""
        row = Delivery.objects.filter(webhook=hook, pk=number).first() if number.isdecimal() else None
        if row is None:
            raise Http404
        if self._slowly():
            self._say(hooks.send_again(row))

    def do_secret(self, hook, _data):
        hook.secret = hooks.new_secret()
        hook.save(update_fields=["secret", "updated_at"])

    def do_remove(self, hook, _data):
        hook.delete()
        return redirect("integrations:webhooks")
