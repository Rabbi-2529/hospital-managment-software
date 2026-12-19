"""One server-side DataTables implementation for the whole project.

Every list screen subclasses `ServerSideDataTableView` instead of hand-rolling paging.
The queryset comes from the model's tenant-scoped default manager, so a list view cannot
accidentally page through another hospital's records.

    class PatientTable(ServerSideDataTableView):
        model = Patient
        permission_required = "patients.view_patient"
        columns = [
            DataTableColumn("mrn", title="MRN"),
            DataTableColumn("full_name", title="Patient"),
            DataTableColumn("actions", orderable=False, searchable=False, render=render_actions),
        ]
"""

import csv
from datetime import date, datetime

from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.functional import Promise
from django.utils.html import conditional_escape, strip_tags
from django.views.generic import View

from .mixins import DashboardMixin


def _local(value):
    return timezone.localtime(value) if timezone.is_aware(value) else value


def shown(value):
    """A cell as the screen shows it.

    DataTables writes cells into the page as HTML, so every piece of text is escaped
    here. Otherwise a patient registered as `<img onerror=...>` runs as a script in the
    browser of whoever opens the list. A renderer that means to send HTML builds it
    with `format_html`, which marks it safe and is let through.

    Left alone, a datetime goes out as raw UTC: six hours out in Dhaka, and on the
    wrong day for anything after midnight.
    """
    if isinstance(value, str | Promise):
        return conditional_escape(value)
    if isinstance(value, dict):
        return {key: shown(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [shown(item) for item in value]
    if isinstance(value, datetime):
        return date_format(_local(value), "j M Y, H:i")
    if isinstance(value, date):
        return date_format(value, "j M Y")
    return value


def exported(value):
    """A cell as a spreadsheet wants it: sortable local times, and a badge's words
    rather than the dict that draws it."""
    if isinstance(value, dict):
        value = value.get("label", "")
    if isinstance(value, datetime):
        return _local(value).strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    return strip_tags(str(value))


class DataTableColumn:
    """One column. `field` defaults to `name` and may span relations (`doctor__full_name`)."""

    #: The cell is a {label, css} pair, for a page that draws its table from the columns.
    is_badge = False

    def __init__(
        self,
        name,
        field=None,
        title=None,
        orderable=True,
        searchable=True,
        render=None,
        css_class="",
        visible=True,
    ):
        self.name = name
        self.field = field or name
        self.title = title or name.replace("_", " ").title()
        self.orderable = orderable
        self.searchable = searchable and bool(field or name)
        self.render = render
        self.css_class = css_class
        self.visible = visible

    def value_for(self, obj, view):
        if self.render:
            return self.render(obj, view)
        value = obj
        for part in self.field.split("__"):
            value = getattr(value, part, None)
            if value is None:
                return ""
        return value


class BaseDataTableView(View):
    """All of the table machinery, with no opinion about who may see it.

    Two concrete bases sit on top: `ServerSideDataTableView` for hospital screens, which
    requires a signed-in user inside a hospital, and `PlatformDataTableView` for the
    platform console, which requires platform staff instead. Keeping the machinery in
    one place means one implementation to fix -- and one guard in
    tests/test_tenant_coverage.py covers both.
    """

    model = None
    queryset = None
    columns: list = []
    default_order = ("-id",)
    max_length = 200
    export_filename = "export"
    permission_required = None

    # ---------------------------------------------------------------- data
    def get_base_queryset(self):
        if self.queryset is not None:
            return self.queryset.all()
        if self.model is None:
            raise NotImplementedError("Set `model` or `queryset` on the view.")
        return self.model.objects.all()

    def get_columns(self):
        return self.columns

    def filter_queryset(self, queryset):
        """Hook for view-specific filters taken from the query string."""
        return queryset

    # ---------------------------------------------------------------- request parsing
    def _search_value(self):
        return (self.request.GET.get("search[value]") or self.request.GET.get("q") or "").strip()

    def _apply_global_search(self, queryset, columns):
        term = self._search_value()
        if not term:
            return queryset
        condition = Q()
        for column in columns:
            if column.searchable:
                condition |= Q(**{f"{column.field}__icontains": term})
        exact = self.exact_search(term)
        if exact is not None:
            condition |= exact
        return queryset.filter(condition) if condition else queryset

    def exact_search(self, term):
        """A Q for a whole-value match, ORed into the search box's. For an encrypted field, found by
        its fingerprint (a patient's national ID). None for none."""
        return None

    def _apply_column_search(self, queryset, columns):
        for index, column in enumerate(columns):
            term = (self.request.GET.get(f"columns[{index}][search][value]") or "").strip()
            if term and column.searchable:
                queryset = queryset.filter(**{f"{column.field}__icontains": term})
        return queryset

    def _apply_ordering(self, queryset, columns):
        order_index = self.request.GET.get("order[0][column]")
        if order_index is None:
            return queryset.order_by(*self.default_order)
        try:
            column = columns[int(order_index)]
        except (ValueError, IndexError):
            return queryset.order_by(*self.default_order)
        if not column.orderable:
            return queryset.order_by(*self.default_order)
        direction = "-" if self.request.GET.get("order[0][dir]") == "desc" else ""
        return queryset.order_by(f"{direction}{column.field}")

    def _page(self, queryset):
        try:
            start = max(0, int(self.request.GET.get("start", 0)))
        except ValueError:
            start = 0
        try:
            length = int(self.request.GET.get("length", 25))
        except ValueError:
            length = 25
        if length < 0:  # DataTables sends -1 for "all"
            length = self.max_length
        length = min(length, self.max_length)
        return queryset[start : start + length]

    # ---------------------------------------------------------------- responses
    def check_permission(self, request):
        """DashboardMixin only checks sign-in and hospital; without this the
        `permission_required` attribute would be decorative and every table endpoint
        readable by any signed-in member of staff."""
        if self.permission_required and not request.user.has_perm(self.permission_required):
            raise PermissionDenied(f"{self.permission_required} is required to read this list.")

    def get(self, request, *args, **kwargs):
        self.check_permission(request)
        columns = self.get_columns()
        queryset = self.filter_queryset(self.get_base_queryset())
        total = queryset.count()

        queryset = self._apply_global_search(queryset, columns)
        queryset = self._apply_column_search(queryset, columns)
        filtered_total = queryset.count()
        queryset = self._apply_ordering(queryset, columns)

        if request.GET.get("export") == "csv":
            from apps.audit import capture

            capture.took(
                request,
                f"list.{self.export_filename}",
                f"{self.export_filename}.csv",
                getattr(request, "tenant", None),
            )
            return self._csv_response(queryset, columns)

        rows = [
            {column.name: shown(column.value_for(obj, self)) for column in columns}
            for obj in self._page(queryset)
        ]
        try:
            draw = int(request.GET.get("draw", 1) or 1)
        except ValueError:
            draw = 1
        return JsonResponse(
            {
                "draw": draw,
                "recordsTotal": total,
                "recordsFiltered": filtered_total,
                "data": rows,
            }
        )

    def _csv_response(self, queryset, columns):
        exportable = [c for c in columns if c.name != "actions"]
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="{self.export_filename}.csv"'
        writer = csv.writer(response)
        writer.writerow([c.title for c in exportable])
        for obj in queryset[: self.max_length * 50]:
            writer.writerow([exported(c.value_for(obj, self)) for c in exportable])
        return response


class ServerSideDataTableView(DashboardMixin, BaseDataTableView):
    """The hospital-facing table: signed in, inside a hospital, permission checked."""
