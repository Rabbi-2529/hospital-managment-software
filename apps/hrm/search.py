"""Staff in the search box, and the staff picker."""

from django.utils.translation import gettext_lazy as _

from apps.core.search import register_search
from apps.core.select2 import register_select2

from .models import Employee


def _employees(term, request):
    for person in Employee.objects.search(term).select_related("designation")[:5]:
        yield {
            "title": person.full_name,
            "subtitle": " / ".join(filter(None, [person.number, str(person.designation or "")])),
            "url": person.get_absolute_url(),
        }


register_search(
    "employees", label=_("Staff"), search=_employees, icon="users", permission="hrm.view_employee"
)
register_select2(
    "employee",
    model=Employee,
    search_fields=["number", "full_name", "phone"],
    label=lambda person: f"{person.full_name} ({person.number})",
    subtitle=lambda person: " / ".join(
        filter(None, [str(person.designation or ""), str(person.department or "")])
    ),
    permission="hrm.view_employee",
    min_length=1,
    order_by=("full_name",),
)
