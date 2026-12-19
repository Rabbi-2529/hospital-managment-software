"""Lab pickers for the shared Select2 registry."""

from apps.core.select2 import register_select2

from .models import LabPackage, LabTest


def _test_label(test):
    return f"{test.code} -- {test.name}"


def _test_subtitle(test):
    bits = [test.get_specimen_display()]
    if test.section_id:
        bits.append(test.section.name)
    if test.is_outsourced:
        bits.append("sent out")
    return " / ".join(bits)


register_select2(
    "lab_test",
    model=LabTest,
    search_fields=["name", "code", "short_name"],
    label=_test_label,
    subtitle=_test_subtitle,
    permission="lab.view_labtest",
    min_length=1,
    order_by=("name",),
)

register_select2(
    "lab_package",
    model=LabPackage,
    search_fields=["name", "code"],
    label=lambda p: p.name,
    permission="lab.view_labpackage",
    min_length=1,
    order_by=("name",),
)
