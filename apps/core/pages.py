"""The page shapes the back-office modules share.

* `SectionMixin`: a section of the dashboard, with its breadcrumb and its branch.
* `ActionsView`: one thing, and everything that can be done to it, on one page.
* `FormPage`: one form that makes or changes one thing.
* `ListPage`: a table. The rows come from its data view.

A refusal is always the same page again with status 400 and what was typed still in it.
"""

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from .datatables import DataTableColumn
from .mixins import DashboardPermissionMixin


def open_column(name):
    """The last column: where the row goes when it is opened."""
    return DataTableColumn(
        "actions", orderable=False, searchable=False, render=lambda row, _view: reverse(name, args=[row.pk])
    )


def badge_column(name="status", title=None, *, orderable=True, label=None):
    """`status` and `status_class` on the row, as the badge `HMS.badge` draws.

    Not orderable when the state is worked out in Python rather than kept in a column.
    """
    column = DataTableColumn(
        name,
        title=title or _("State"),
        searchable=False,
        orderable=orderable,
        render=lambda row, _view: {
            "label": label(row) if label else getattr(row, f"get_{name}_display")(),
            "css": getattr(row, f"{name}_class"),
        },
    )
    column.is_badge = True
    return column


def say(request, exc):
    for message in exc.messages:
        messages.error(request, message)


class SectionMixin(DashboardPermissionMixin):
    #: (label, url name) of the section's first page, and who may open that page.
    section = (_("Dashboard"), "core:dashboard")
    section_permission = ""
    crumb = None  # (label, url name) of a page in between

    def branch(self):
        from apps.masters.models import Branch

        branch = self.request.branch or Branch.objects.usable().first()
        if branch is None:
            raise ValidationError(_("Add a branch first."))
        return branch

    def likely_branch(self):
        """The branch to fill a form in with, or None. For a form that is only being
        shown: a hospital with no branch yet still gets the page, and is told when it saves."""
        from apps.masters.models import Branch

        return self.request.branch or Branch.objects.usable().first()

    def here(self):
        """The branch being worked in, as a filter. Nothing when they work in all of them."""
        return {"branch": self.request.branch} if self.request.branch else {}

    def form_args(self):
        return {"tenant": self.request.tenant, "branch": self.request.branch, "actor": self.request.user}

    def page(self, template, context, status=200):
        user, title = self.request.user, context.get("page_title") or self.page_title
        label, name = self.section
        opens = not self.section_permission or user.has_perm(self.section_permission)
        crumbs = [{"label": label, **({"url": reverse(name)} if opens else {})}]
        if self.crumb:
            crumbs.append({"label": self.crumb[0], "url": reverse(self.crumb[1])})
        context = {
            "active_menu": self.active_menu,
            "page_title": title,
            "breadcrumbs": [*crumbs, {"label": title}],
            **context,
        }
        return render(self.request, template, context, status=status)


class ActionsMixin:
    """POST `action=<name>` runs `do_<name>(thing, data)` if this person may."""

    #: action: (permission, form class or None, what to say afterwards)
    ACTIONS = {}
    template = ""

    def find(self, pk):
        raise NotImplementedError

    def context(self, thing):
        raise NotImplementedError

    def form(self, name, thing, data=None):
        args = [data, self.request.FILES] if data is not None else []
        return self.ACTIONS[name][1](*args, **self.form_args())

    def respond(self, thing, status=200, **extra):
        may = {name for name, (perm, *_rest) in self.ACTIONS.items() if self.request.user.has_perm(perm)}
        return self.page(self.template, {"may": may, **self.context(thing), **extra}, status=status)

    def get(self, request, pk):
        return self.respond(self.find(pk))

    def post(self, request, pk):
        thing, name = self.find(pk), request.POST.get("action") or ""
        if name not in self.ACTIONS:
            raise PermissionDenied
        perm, form_class, done = self.ACTIONS[name]
        if not request.user.has_perm(perm):
            raise PermissionDenied
        form = self.form(name, thing, request.POST) if form_class else None
        if form is None or form.is_valid():
            try:
                answer = getattr(self, f"do_{name}")(thing, form.cleaned_data if form else request.POST)
            except ValidationError as exc:
                if form is None:
                    say(request, exc)
                    return self.respond(self.find(pk), status=400)
                form.add_error(None, exc)
            else:
                if done:
                    messages.success(request, done)
                return answer or redirect(request.path)
        return self.respond(self.find(pk), status=400, **{f"{name}_form": form, "opened": name})


class ActionsView(ActionsMixin, SectionMixin, View):
    pass


class FormPage(SectionMixin, View):
    """`save(form)` does the work and returns what was made."""

    form_class = None
    template = "core/form_page.html"
    save_label = _("Save")
    done = _("Saved.")
    intro = ""

    def form(self, data=None):
        args = [data, self.request.FILES] if data is not None else []
        kwargs = {} if data is not None else {"initial": self.initial()}
        return self.form_class(*args, **kwargs, **self.form_args())

    def initial(self):
        return {}

    def extra(self):
        return {}

    def respond(self, form, status=200):
        context = {"form": form, "save_label": self.save_label, "intro": self.intro, **self.extra()}
        return self.page(self.template, context, status=status)

    def get(self, request, *args, **kwargs):
        return self.respond(self.form())

    def post(self, request, *args, **kwargs):
        form = self.form(request.POST)
        if form.is_valid():
            try:
                made = self.save(form)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                if self.done:
                    messages.success(request, self.done)
                return self.after(made)
        return self.respond(form, status=400)

    def save(self, form):
        raise NotImplementedError

    def after(self, made):
        return redirect(made.get_absolute_url())


class EditPage(FormPage):
    """A `FormPage` over a model form and a row that is already there."""

    def row(self):
        raise NotImplementedError

    def form(self, data=None):
        args = [data, self.request.FILES] if data is not None else []
        return self.form_class(*args, instance=self.row(), **self.form_args())

    def save(self, form):
        return form.save()


class ListPage(SectionMixin, View):
    """`table` is the data view; its columns draw the table, so they are written once."""

    template = "core/table_page.html"
    table = None
    data_url = ""
    #: [(show, label)], the first being everything.
    filters = ()
    #: (label, url name, permission) for the button at the top.
    add = None
    intro = ""

    def get(self, request):
        show = request.GET.get("show", "")
        carried = request.GET.copy()
        carried["show"] = show
        context = {
            "show": show,
            "filters": self.filters,
            "columns": self.table.columns,
            "data_url": f"{reverse(self.data_url)}?{carried.urlencode()}",
            "table_id": f"{self.data_url.replace(':', '-').replace('_', '-')}-table",
            "intro": self.intro,
        }
        if self.add and request.user.has_perm(self.add[2]):
            context |= {"add_label": self.add[0], "add_url": reverse(self.add[1])}
        return self.page(self.template, {**context, **self.extra()})

    def extra(self):
        return {}
