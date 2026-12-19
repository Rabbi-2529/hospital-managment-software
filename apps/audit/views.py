from django.apps import apps
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.utils.text import capfirst
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from apps.core.crypto import is_encrypted
from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.pages import ListPage, SectionMixin, open_column

from . import capture
from .models import Action, AuditEntry

PERM = "audit.view_auditentry"


def _shown(value):
    """An encrypted value kept in the trail (a deleted row's) is shown as dots, never decrypted here."""
    return "•••" if is_encrypted(value) else value


def _labels(entry):
    """{stored name: the field's own label}, for a kind that still exists."""
    try:
        model = apps.get_model(entry.model)
    except (LookupError, ValueError):
        return {}
    found = {}
    for field in model._meta.concrete_fields:
        found[field.attname] = found[field.name] = capfirst(field.verbose_name)
    return found


def _changed(entry, _view):
    if entry.action == Action.UPDATE:
        labels = _labels(entry)
        return ", ".join(str(labels.get(name, name)) for name in sorted(entry.changes))[:120]
    return ""


class AuditTable(ServerSideDataTableView):
    permission_required = PERM
    export_filename = "audit-trail"
    default_order = ("-at",)
    columns = [
        DataTableColumn(
            "at",
            title=_("When"),
            searchable=False,
            render=lambda o, v: timezone.localtime(o.at).strftime("%Y-%m-%d %H:%M"),
        ),
        DataTableColumn("who", title=_("Who")),
        DataTableColumn(
            "action", title=_("What happened"), searchable=False, render=lambda o, v: o.get_action_display()
        ),
        DataTableColumn("model", title=_("Kind"), render=lambda o, v: str(o.kind_label)),
        DataTableColumn("object_repr", title=_("What")),
        DataTableColumn("changes", title=_("Changed"), orderable=False, searchable=False, render=_changed),
        DataTableColumn("ip_address", title=_("IP"), searchable=False),
        open_column("audit:entry"),
    ]

    def get_base_queryset(self):
        rows = AuditEntry.for_tenant(self.request.tenant)
        get = self.request.GET
        if get.get("show") in Action.values:
            rows = rows.filter(action=get["show"])
        if get.get("model"):
            rows = rows.filter(model=get["model"])
        if get.get("object"):
            rows = rows.filter(object_id=get["object"])
        return rows


class AuditMixin(SectionMixin):
    section = (_("Administration"), "audit:list")
    section_permission = PERM


class AuditListView(AuditMixin, ListPage):
    permission_required = PERM
    page_title = _("Audit trail")
    active_menu = "audit"
    table = AuditTable
    data_url = "audit:table"
    intro = _(
        "Every change made here: who made it, when, from where, and what it was before. "
        "Opening a patient's record and downloading a report are written down too."
    )
    filters = [
        ("", _("Everything")),
        (Action.UPDATE, _("Changed")),
        (Action.CREATE, _("Added")),
        (Action.DELETE, _("Deleted")),
        (Action.VIEW, _("Records opened")),
        (Action.EXPORT, _("Downloaded")),
    ]


class AuditEntryView(AuditMixin, View):
    permission_required = PERM
    active_menu = "audit"
    crumb = (_("Audit trail"), "audit:list")

    def find(self, pk):
        return get_object_or_404(AuditEntry.for_tenant(self.request.tenant), pk=pk)

    def get(self, request, pk):
        entry = self.find(pk)
        rows = []
        if entry.action == Action.UPDATE:
            rows = [(k, v[0], v[1]) for k, v in sorted(entry.changes.items())]
        elif entry.action == Action.CREATE:
            rows = [(k, "", v) for k, v in sorted(entry.changes.items())]
        elif entry.action == Action.DELETE:
            rows = [(k, v, "") for k, v in sorted(entry.changes.get("row", {}).get("fields", {}).items())]
        labels = _labels(entry)
        rows = [(labels.get(name, name), _shown(before), _shown(after)) for name, before, after in rows]
        return self.page(
            "audit/entry.html",
            {
                "page_title": f"{entry.get_action_display()}: {entry.object_repr}",
                "entry": entry,
                "rows": rows,
                "can_restore": entry.action == Action.DELETE
                and request.user.has_perm("audit.restore_auditentry"),
                "history": AuditEntry.for_tenant(request.tenant)
                .filter(model=entry.model, object_id=entry.object_id)
                .exclude(pk=entry.pk)[:20],
            },
        )

    def post(self, request, pk):
        if not request.user.has_perm("audit.restore_auditentry"):
            raise PermissionDenied
        entry = self.find(pk)
        try:
            capture.restore(entry, actor=request.user)
        except ValueError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, _("%(what)s is back.") % {"what": entry.object_repr})
        return redirect(entry.get_absolute_url())
