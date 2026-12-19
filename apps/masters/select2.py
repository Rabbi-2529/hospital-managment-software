"""Select2 feeds for the master lists.

Registered at app-ready so every later phase can put a searchable picker on a form
without writing an endpoint. Each one carries the permission that guards it: the
generic endpoint refuses the request when the signed-in person lacks it.
"""

from apps.core.select2 import register_select2

from . import models


def _code_and_name(obj):
    code = getattr(obj, "code", "") or ""
    return f"{code} -- {obj}" if code else str(obj)


def register_all():
    register_select2(
        "branch",
        model=models.Branch,
        search_fields=["name", "code", "city"],
        label=_code_and_name,
        permission="masters.view_branch",
        order_by=("-is_main", "name"),
    )
    register_select2(
        "department",
        model=models.Department,
        search_fields=["name", "code"],
        label=str,
        subtitle=lambda o: o.branch.name,
        permission="masters.view_department",
    )
    register_select2(
        "designation",
        model=models.Designation,
        search_fields=["name", "code"],
        label=str,
        permission="masters.view_designation",
    )
    register_select2(
        "ward",
        model=models.Ward,
        search_fields=["name", "code"],
        label=str,
        subtitle=lambda o: o.floor.block.branch.name,
        permission="masters.view_ward",
    )
    register_select2(
        "room",
        model=models.Room,
        search_fields=["number", "name", "ward__name"],
        label=str,
        subtitle=lambda o: o.ward.name,
        permission="masters.view_room",
    )
    register_select2(
        "bed",
        model=models.Bed,
        search_fields=["number", "room__number", "room__ward__name"],
        label=str,
        subtitle=lambda o: o.get_status_display(),
        permission="masters.view_bed",
    )
    register_select2(
        "bed_type",
        model=models.BedType,
        search_fields=["name", "code"],
        label=str,
        permission="masters.view_bedtype",
    )
    register_select2(
        "service",
        model=models.Service,
        search_fields=["name", "code"],
        label=_code_and_name,
        subtitle=lambda o: o.category.name,
        permission="masters.view_service",
    )
    register_select2(
        "service_category",
        model=models.ServiceCategory,
        search_fields=["name", "code"],
        label=str,
        permission="masters.view_servicecategory",
    )
    register_select2(
        "unit",
        model=models.Unit,
        search_fields=["name", "symbol"],
        label=lambda o: f"{o.name} ({o.symbol})",
        permission="masters.view_unit",
    )
    register_select2(
        "tax",
        model=models.Tax,
        search_fields=["name"],
        label=str,
        permission="masters.view_tax",
    )
    register_select2(
        "discount_reason",
        model=models.DiscountReason,
        search_fields=["name", "code"],
        label=str,
        permission="masters.view_discountreason",
    )
    register_select2(
        "payment_mode",
        model=models.PaymentMode,
        search_fields=["name", "code"],
        label=str,
        permission="masters.view_paymentmode",
    )
    register_select2(
        "medicine_category",
        model=models.MedicineCategory,
        search_fields=["name", "code"],
        label=str,
        permission="masters.view_medicinecategory",
    )
    register_select2(
        "shift",
        model=models.Shift,
        search_fields=["name", "code"],
        label=str,
        permission="masters.view_shift",
    )
    # ICD-10 runs to tens of thousands of rows, so make the person type something
    # before the first query, and search the code as well as the title.
    register_select2(
        "diagnosis",
        model=models.Diagnosis,
        search_fields=["code", "title"],
        label=str,
        subtitle=lambda o: o.chapter,
        permission="masters.view_diagnosis",
        min_length=2,
        order_by=("code",),
        # ICD-10 is the same published standard for everyone and holds no hospital's
        # data, so there is nothing here to scope and nothing to leak.
        global_reference=True,
    )


register_all()
