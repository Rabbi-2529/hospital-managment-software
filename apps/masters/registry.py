"""One description per master list; the views are generic.

Nineteen lists that all do the same four things do not want nineteen copies of a view,
a table, a form and four templates. They want one description each, and one set of
screens that reads it. Adding a master later is a dozen lines here, and it arrives
with a searchable table, CSV and Excel export, bulk import, and create/edit/delete
screens already permission-checked.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from django.apps import apps as django_apps
from django.urls import reverse

from apps.core.datatables import DataTableColumn


@dataclass
class MasterSpec:
    slug: str
    model_label: str
    title: str
    plural: str
    group: str
    columns: list
    form_fields: list
    #: Columns a bulk import accepts, in the order the downloadable template shows.
    import_fields: list = field(default_factory=list)
    #: Fields naming another master, as {field: (model_label, lookup_field)}. The
    #: importer resolves these by code or name so a spreadsheet never holds a row id.
    import_lookups: dict = field(default_factory=dict)
    hint: str = ""
    order: tuple = ()
    select_related: tuple = ()
    queryset_hook: Callable = None
    #: Lists that only make sense once something else exists.
    requires: tuple = ()

    @property
    def model(self):
        return django_apps.get_model(self.model_label)

    @property
    def app_label(self):
        return self.model_label.split(".")[0].lower()

    @property
    def model_name(self):
        return self.model_label.split(".")[1].lower()

    def perm(self, action):
        return f"{self.app_label}.{action}_{self.model_name}"

    def url(self, name, **kwargs):
        return reverse(f"masters:{name}", kwargs={"slug": self.slug, **kwargs})

    def queryset(self):
        queryset = self.model.objects.all()
        if self.select_related:
            queryset = queryset.select_related(*self.select_related)
        if self.queryset_hook:
            queryset = self.queryset_hook(queryset)
        if self.order:
            queryset = queryset.order_by(*self.order)
        return queryset


REGISTRY: dict[str, MasterSpec] = {}


def register(spec):
    REGISTRY[spec.slug] = spec
    return spec


def get_spec(slug):
    return REGISTRY.get(slug)


def specs_by_group():
    """The registry grouped for the index page, in declaration order."""
    groups = {}
    for spec in REGISTRY.values():
        groups.setdefault(spec.group, []).append(spec)
    return groups


def col(name, title=None, **kwargs):
    return DataTableColumn(name, title=title, **kwargs)


def yes_no(attr):
    def render(obj, _value):
        return "Yes" if getattr(obj, attr) else "No"

    return render


def _build():
    # ------------------------------------------------------------- organisation
    register(
        MasterSpec(
            slug="branches",
            model_label="masters.Branch",
            title="Branch",
            plural="Branches",
            group="Organisation",
            hint="Each site people can walk into. Almost everything else is recorded against one.",
            columns=[
                col("name", "Name"),
                col("code", "Code"),
                col("city", "City"),
                col("phone", "Phone"),
                col("is_main", "Main", searchable=False, render=yes_no("is_main")),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=[
                "name",
                "code",
                "is_main",
                "phone",
                "email",
                "address",
                "city",
                "district",
                "licence_no",
                "opened_on",
                "is_active",
            ],
            import_fields=["name", "code", "phone", "email", "address", "city", "district"],
            order=("-is_main", "name"),
            queryset_hook=lambda qs: qs.alive(),
        )
    )
    register(
        MasterSpec(
            slug="departments",
            model_label="masters.Department",
            title="Department",
            plural="Departments",
            group="Organisation",
            hint="Per branch, because two sites each have their own staff and rooms.",
            columns=[
                col("name", "Name"),
                col("code", "Code"),
                col("branch", field="branch__name", title="Branch"),
                col("kind", "Kind", render=lambda o, v: o.get_kind_display()),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=["branch", "name", "code", "kind", "head", "phone_extension", "is_active"],
            import_fields=["branch", "name", "code", "kind"],
            import_lookups={"branch": ("masters.Branch", "code")},
            select_related=("branch",),
            requires=("branches",),
        )
    )
    register(
        MasterSpec(
            slug="designations",
            model_label="masters.Designation",
            title="Designation",
            plural="Designations",
            group="Organisation",
            hint="Job titles, used by staff records and the duty roster.",
            columns=[
                col("name", "Name"),
                col("code", "Code"),
                col("rank", "Rank"),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=["name", "code", "rank", "is_active"],
            import_fields=["name", "code", "rank"],
        )
    )
    register(
        MasterSpec(
            slug="shifts",
            model_label="masters.Shift",
            title="Shift",
            plural="Shifts",
            group="Organisation",
            hint="A shift that ends at or before it starts runs overnight.",
            columns=[
                col("name", "Name"),
                col("code", "Code"),
                col("branch", field="branch__name", title="Branch"),
                col("starts_at", "From"),
                col("ends_at", "To"),
                col(
                    "night", "Overnight", searchable=False, orderable=False, render=yes_no("crosses_midnight")
                ),
            ],
            form_fields=["branch", "name", "code", "starts_at", "ends_at", "grace_minutes", "is_active"],
            import_fields=["name", "code", "starts_at", "ends_at"],
            select_related=("branch",),
        )
    )
    register(
        MasterSpec(
            slug="holidays",
            model_label="masters.Holiday",
            title="Holiday",
            plural="Holidays",
            group="Organisation",
            hint="Leave the branch empty for a holiday the whole group observes.",
            columns=[
                col("name", "Name"),
                col("day", "Date"),
                col("branch", field="branch__name", title="Branch"),
                col("repeats_yearly", "Every year", searchable=False, render=yes_no("repeats_yearly")),
                col("note", "Note"),
            ],
            form_fields=["branch", "name", "day", "repeats_yearly", "note"],
            import_fields=["name", "day", "note"],
            select_related=("branch",),
            order=("day",),
        )
    )

    # -------------------------------------------------------------------- estate
    register(
        MasterSpec(
            slug="blocks",
            model_label="masters.Block",
            title="Block",
            plural="Blocks",
            group="Estate",
            hint="Buildings on a branch's site.",
            columns=[
                col("name", "Name"),
                col("code", "Code"),
                col("branch", field="branch__name", title="Branch"),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=["branch", "name", "code", "is_active"],
            import_fields=["branch", "name", "code"],
            import_lookups={"branch": ("masters.Branch", "code")},
            select_related=("branch",),
            requires=("branches",),
        )
    )
    register(
        MasterSpec(
            slug="floors",
            model_label="masters.Floor",
            title="Floor",
            plural="Floors",
            group="Estate",
            hint="Ground is level 0; basements are negative.",
            columns=[
                col("name", "Name"),
                col("level", "Level"),
                col("block", field="block__name", title="Block"),
                col("branch", field="block__branch__name", title="Branch", orderable=False),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=["block", "name", "level", "is_active"],
            import_fields=["block", "name", "level"],
            import_lookups={"block": ("masters.Block", "code")},
            select_related=("block", "block__branch"),
            requires=("blocks",),
        )
    )
    register(
        MasterSpec(
            slug="wards",
            model_label="masters.Ward",
            title="Ward",
            plural="Wards",
            group="Estate",
            columns=[
                col("name", "Name"),
                col("code", "Code"),
                col("floor", field="floor__name", title="Floor"),
                col("department", field="department__name", title="Department"),
                col("gender", "Admits", render=lambda o, v: o.get_gender_display()),
                col("beds", "Beds", searchable=False, orderable=False, render=lambda o, v: o.bed_count),
            ],
            form_fields=["floor", "department", "name", "code", "gender", "phone_extension", "is_active"],
            import_fields=["floor", "name", "code", "gender"],
            import_lookups={"floor": ("masters.Floor", "name")},
            select_related=("floor", "department"),
            requires=("floors",),
        )
    )
    register(
        MasterSpec(
            slug="rooms",
            model_label="masters.Room",
            title="Room",
            plural="Rooms",
            group="Estate",
            columns=[
                col("number", "Number"),
                col("name", "Name"),
                col("ward", field="ward__name", title="Ward"),
                col("has_attached_bath", "Bathroom", searchable=False, render=yes_no("has_attached_bath")),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=["ward", "number", "name", "has_attached_bath", "is_active"],
            import_fields=["ward", "number", "name"],
            import_lookups={"ward": ("masters.Ward", "code")},
            select_related=("ward",),
            requires=("wards",),
        )
    )
    register(
        MasterSpec(
            slug="bed-types",
            model_label="masters.BedType",
            title="Bed type",
            plural="Bed types",
            group="Estate",
            hint="The daily charge is a service, so its price follows the branch price list.",
            columns=[
                col("name", "Name"),
                col("code", "Code"),
                col("service", field="service__name", title="Daily charge"),
                col("description", "Description"),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=["name", "code", "service", "nursing_service", "description", "is_active"],
            select_related=("service", "nursing_service"),
            requires=("services",),
        )
    )
    register(
        MasterSpec(
            slug="beds",
            model_label="masters.Bed",
            title="Bed",
            plural="Beds",
            group="Estate",
            hint="Whether a bed is free is not set here: it follows from who is admitted. Use the bed board.",
            columns=[
                col("number", "Number"),
                col("room", field="room__number", title="Room"),
                col("ward", field="room__ward__name", title="Ward"),
                col("bed_type", field="bed_type__name", title="Type"),
                col("status", "Status", render=lambda o, v: o.get_status_display()),
            ],
            form_fields=["room", "bed_type", "number", "is_active"],
            import_fields=["room", "number", "bed_type"],
            import_lookups={
                "room": ("masters.Room", "number"),
                "bed_type": ("masters.BedType", "code"),
            },
            select_related=("room", "room__ward", "bed_type"),
            requires=("rooms", "bed-types"),
        )
    )

    # ----------------------------------------------------- catalogue and finance
    register(
        MasterSpec(
            slug="service-categories",
            model_label="masters.ServiceCategory",
            title="Service category",
            plural="Service categories",
            group="Catalogue & finance",
            columns=[
                col("name", "Name"),
                col("code", "Code"),
                col("kind", "Kind", render=lambda o, v: o.get_kind_display()),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=["name", "code", "kind", "is_active"],
            import_fields=["name", "code", "kind"],
        )
    )
    register(
        MasterSpec(
            slug="services",
            model_label="masters.Service",
            title="Service",
            plural="Services",
            group="Catalogue & finance",
            hint="Anything that can appear as a line on a bill. Branch prices are set on each service.",
            columns=[
                col("name", "Name"),
                col("code", "Code"),
                col("category", field="category__name", title="Category"),
                col("base_price", "Standard price"),
                col("tax", field="tax__name", title="Tax"),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=[
                "category",
                "department",
                "name",
                "code",
                "unit",
                "base_price",
                "is_taxable",
                "tax",
                "allow_discount",
                "is_active",
            ],
            import_fields=["category", "name", "code", "base_price"],
            import_lookups={"category": ("masters.ServiceCategory", "code")},
            select_related=("category", "tax"),
            requires=("service-categories",),
        )
    )
    register(
        MasterSpec(
            slug="units",
            model_label="masters.Unit",
            title="Unit",
            plural="Units",
            group="Catalogue & finance",
            columns=[
                col("name", "Name"),
                col("symbol", "Symbol"),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=["name", "symbol", "is_active"],
            import_fields=["name", "symbol"],
        )
    )
    register(
        MasterSpec(
            slug="taxes",
            model_label="masters.Tax",
            title="Tax",
            plural="Taxes",
            group="Catalogue & finance",
            columns=[
                col("name", "Name"),
                col("rate", "Rate (%)"),
                col("is_inclusive", "Price includes it", searchable=False, render=yes_no("is_inclusive")),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=["name", "rate", "is_inclusive", "is_active"],
            import_fields=["name", "rate"],
        )
    )
    register(
        MasterSpec(
            slug="discount-reasons",
            model_label="masters.DiscountReason",
            title="Discount reason",
            plural="Discount reasons",
            group="Catalogue & finance",
            hint="Every discount has to name one, so they can be audited later.",
            columns=[
                col("name", "Reason"),
                col("code", "Code"),
                col("max_percent", "Maximum (%)"),
                col("needs_approval", "Needs approval", searchable=False, render=yes_no("needs_approval")),
            ],
            form_fields=["name", "code", "max_percent", "needs_approval", "is_active"],
            import_fields=["name", "code", "max_percent"],
        )
    )
    register(
        MasterSpec(
            slug="payment-modes",
            model_label="masters.PaymentMode",
            title="Payment mode",
            plural="Payment modes",
            group="Catalogue & finance",
            hint="How patients pay. Separate from how this hospital pays its own subscription.",
            columns=[
                col("name", "Name"),
                col("code", "Code"),
                col("kind", "Kind", render=lambda o, v: o.get_kind_display()),
                col(
                    "needs_reference", "Reference needed", searchable=False, render=yes_no("needs_reference")
                ),
            ],
            form_fields=["name", "code", "kind", "needs_reference", "is_active"],
            import_fields=["name", "code", "kind"],
        )
    )
    register(
        MasterSpec(
            slug="medicine-categories",
            model_label="masters.MedicineCategory",
            title="Medicine category",
            plural="Medicine categories",
            group="Catalogue & finance",
            columns=[
                col("name", "Name"),
                col("code", "Code"),
                col("parent", field="parent__name", title="Within"),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=["name", "code", "parent", "is_active"],
            import_fields=["name", "code"],
            select_related=("parent",),
        )
    )
    register(
        MasterSpec(
            slug="medicines",
            model_label="masters.Medicine",
            title="Medicine",
            plural="Medicines",
            group="Catalogue & finance",
            hint=(
                "What a prescription can name. Phase 15's pharmacy hangs stock, "
                "batches and expiry off these rows rather than keeping a list of "
                "its own, so a doctor and the dispensing counter never disagree "
                "about what a medicine is."
            ),
            columns=[
                col("brand_name", "Brand"),
                col("generic_name", "Generic"),
                col("strength", "Strength"),
                col("dose_form", "Form", render=lambda o, v: o.get_dose_form_display()),
                col("category", field="category__name", title="Category"),
                col("manufacturer", "Maker"),
                col("is_active", "Active", searchable=False, render=yes_no("is_active")),
            ],
            form_fields=[
                "brand_name",
                "generic_name",
                "strength",
                "dose_form",
                "category",
                "manufacturer",
                "code",
                "barcode",
                "strip_size",
                "units_per_pack",
                "mrp",
                "is_controlled",
                "is_high_alert",
                "is_discontinued",
                "default_dose",
                "default_frequency",
                "default_duration",
                "default_instructions",
                "is_active",
            ],
            import_fields=[
                "brand_name",
                "generic_name",
                "strength",
                "dose_form",
                "manufacturer",
                "code",
                "barcode",
                "strip_size",
                "units_per_pack",
                "mrp",
            ],
            select_related=("category",),
            order=("brand_name",),
        )
    )


_build()
