"""The blood bank's screens: donors, bags, the shelf and the wards' requests."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.pages import (
    ActionsView,
    EditPage,
    FormPage,
    ListPage,
    SectionMixin,
    badge_column,
    open_column,
)
from apps.ipd.models import Admission
from apps.lab import barcode
from apps.patients.models import BloodGroup

from . import bank
from .forms import (
    AskForm,
    BringBackForm,
    CampForm,
    DeferForm,
    DonationForm,
    DonorForm,
    GroupForm,
    MatchForm,
    ReactionForm,
    ReasonForm,
    ReceiveForm,
    ScreeningForm,
    SeparateForm,
    ShelfForm,
)
from .models import (
    GROUPS,
    RETURN_MINUTES,
    BloodIssue,
    BloodRequest,
    BloodUnit,
    Camp,
    Donation,
    DonationStatus,
    Donor,
    RequestStatus,
    UnitStatus,
    Urgency,
)


class BankMixin(SectionMixin):
    section = (_("Blood bank"), "bloodbank:home")
    section_permission = "bloodbank.view_bloodunit"
    active_menu = "bloodbank"


class OfBranch:
    """Rows of the branch being worked in, or of all of them. Goes before the table class."""

    branch_field = "branch"
    related = ()

    def get_base_queryset(self):
        rows = self.model.objects.select_related(*self.related) if self.related else self.model.objects.all()
        return rows.filter(**{self.branch_field: self.request.branch}) if self.request.branch else rows


# ------------------------------------------------------------------------ home


class HomeView(BankMixin, View):
    permission_required = "bloodbank.view_bloodunit"
    page_title = _("Blood bank")

    def get(self, request):
        here = self.here()
        units, waiting = BloodUnit.objects.filter(**here), BloodRequest.objects.waiting().filter(**here)
        untested = Donation.objects.filter(status=DonationStatus.TAKEN, **here)
        short = bank.shortages(request.branch)
        if request.user.has_perm("bloodbank.view_donor"):
            for row in short:
                ready = Donor.objects.can_give().filter(blood_group=row["group"], may_call=True)
                row["donors"] = ready.count()
        return self.page(
            "bloodbank/home.html",
            {
                "breadcrumbs": [],
                "groups": [group for group, _label in GROUPS],
                "table": bank.stock_table(request.branch),
                "shortages": short,
                "requests": waiting.by_urgency().select_related("patient", "component")[:12],
                "waiting_count": waiting.count(),
                "untested": untested.select_related("donor")[:8],
                "untested_count": untested.count(),
                "expiring": units.expiring().select_related("component")[:8],
                "expiring_count": units.expiring().count(),
                "expired_count": units.expired().count(),
            },
        )

    def post(self, request):
        """Throw away everything past its date."""
        if not request.user.has_perm("bloodbank.discard_bloodunit"):
            raise PermissionDenied
        count = bank.discard_expired(request.tenant, actor=request.user)
        messages.success(request, _("%(n)s expired unit(s) taken out of stock.") % {"n": count})
        return redirect("bloodbank:home")


class MinimumsView(BankMixin, View):
    """How many of each to keep. One box for each cell of the stock table."""

    permission_required = "bloodbank.change_bloodminimum"
    page_title = _("Least to keep")

    def respond(self, table, status=200):
        context = {"table": table, "groups": [group for group, _label in GROUPS]}
        return self.page("bloodbank/minimums.html", context, status=status)

    def get(self, request):
        return self.respond(bank.stock_table())

    def post(self, request):
        table, wanted, bad = bank.stock_table(), {}, False
        for row in table:
            for cell in row["cells"]:
                typed = request.POST.get(f"least_{row['component'].pk}_{cell['group']}", "").strip() or "0"
                cell["least"] = typed
                if typed.isdigit() and int(typed) <= 999:
                    wanted[(row["component"].pk, cell["group"])] = int(typed)
                else:
                    bad = True
        if bad:
            messages.error(request, _("Enter whole numbers up to 999."))
            return self.respond(table, status=400)
        bank.set_minimums(request.tenant, wanted)
        messages.success(request, _("Saved."))
        return redirect("bloodbank:home")


# ---------------------------------------------------------------------- donors


class DonorTable(ServerSideDataTableView):
    model = Donor
    permission_required = "bloodbank.view_donor"
    export_filename = "donors"
    default_order = ("full_name",)
    columns = [
        DataTableColumn("number", title=_("No.")),
        DataTableColumn("full_name", title=_("Name")),
        DataTableColumn("blood_group", title=_("Group")),
        DataTableColumn("phone", title=_("Phone")),
        DataTableColumn("last_gave_on", title=_("Last gave"), searchable=False),
        badge_column(orderable=False),
        open_column("bloodbank:donor"),
    ]

    def filter_queryset(self, queryset):
        show, group = self.request.GET.get("show"), self.request.GET.get("group")
        if show in ("ready", "call"):
            queryset = queryset.can_give()
        if show == "call":
            queryset = queryset.filter(may_call=True)
        if show == "deferred":
            queryset = queryset.filter(Q(never_again=True) | Q(deferred_until__gt=timezone.localdate()))
        return queryset.filter(blood_group=group) if group in BloodGroup.values else queryset


class DonorListView(BankMixin, ListPage):
    permission_required = "bloodbank.view_donor"
    page_title = _("Donors")
    active_menu = "bloodbank_donors"
    table, data_url = DonorTable, "bloodbank:donors_data"
    filters = [
        ("", _("All")),
        ("ready", _("Can give")),
        ("call", _("Can be called")),
        ("deferred", _("Deferred")),
    ]
    add = (_("Register a donor"), "bloodbank:donor_add", "bloodbank.add_donor")

    def extra(self):
        group = self.request.GET.get("group")
        return {"intro": _("Only group %(g)s.") % {"g": group}} if group in BloodGroup.values else {}


class DonorAddView(BankMixin, FormPage):
    permission_required = "bloodbank.add_donor"
    page_title = _("Register a donor")
    active_menu, crumb = "bloodbank_donors", (_("Donors"), "bloodbank:donors")
    form_class, done = DonorForm, _("Registered.")

    def save(self, form):
        return bank.register_donor(form.save(commit=False), actor=self.request.user)


class DonorEditView(BankMixin, EditPage):
    permission_required = "bloodbank.change_donor"
    page_title = _("Change a donor")
    active_menu, crumb = "bloodbank_donors", (_("Donors"), "bloodbank:donors")
    form_class = DonorForm

    def row(self):
        return get_object_or_404(Donor.objects.all(), pk=self.kwargs["pk"])


class DonorView(BankMixin, ActionsView):
    permission_required = "bloodbank.view_donor"
    active_menu, crumb = "bloodbank_donors", (_("Donors"), "bloodbank:donors")
    template = "bloodbank/donor.html"
    ACTIONS = {
        "take": ("bloodbank.add_donation", DonationForm, _("Bag recorded.")),
        "defer": ("bloodbank.change_donor", DeferForm, _("Deferred.")),
        "allow": ("bloodbank.change_donor", ReasonForm, _("They can give again.")),
    }

    def find(self, pk):
        return get_object_or_404(Donor.objects.all(), pk=pk)

    def context(self, donor):
        args = self.form_args()
        now = timezone.localtime().replace(second=0, microsecond=0)
        camp = Camp.objects.filter(on_date=now.date()).first()
        return {
            "donor": donor,
            "page_title": donor.full_name,
            "donations": donor.donations.select_related("camp", "for_patient"),
            "take_form": DonationForm(initial={"taken_at": now, "camp": camp}, **args),
            "defer_form": DeferForm(**args),
            "allow_form": ReasonForm(**args),
        }

    def do_take(self, donor, data):
        donation = bank.take_donation(donor, branch=self.branch(), actor=self.request.user, **data)
        return redirect(donation.get_absolute_url())

    def do_defer(self, donor, data):
        bank.defer(donor, **data)

    def do_allow(self, donor, data):
        bank.allow_again(donor, **data)


# ----------------------------------------------------------------------- camps


class CampTable(OfBranch, ServerSideDataTableView):
    model = Camp
    permission_required = "bloodbank.view_camp"
    export_filename = "camps"
    default_order = ("-on_date", "-pk")
    columns = [
        DataTableColumn("on_date", title=_("Date"), searchable=False),
        DataTableColumn("name", title=_("Name")),
        DataTableColumn("place", title=_("Place")),
        DataTableColumn("organiser", title=_("With")),
        DataTableColumn("target", title=_("Hoped for"), searchable=False),
        DataTableColumn(
            "bags",
            title=_("Bags"),
            searchable=False,
            orderable=False,
            render=lambda row, _view: row.donations.count(),
        ),
        open_column("bloodbank:camp"),
    ]


class CampListView(BankMixin, ListPage):
    permission_required = "bloodbank.view_camp"
    page_title = _("Donation camps")
    active_menu = "bloodbank_camps"
    table, data_url = CampTable, "bloodbank:camps_data"
    add = (_("Plan a camp"), "bloodbank:camp_add", "bloodbank.add_camp")


class CampAddView(BankMixin, FormPage):
    permission_required = "bloodbank.add_camp"
    page_title = _("Plan a camp")
    active_menu, crumb = "bloodbank_camps", (_("Donation camps"), "bloodbank:camps")
    form_class = CampForm

    def initial(self):
        return {"branch": self.likely_branch(), "on_date": timezone.localdate()}

    def save(self, form):
        form.instance.created_by = self.request.user
        return form.save()


class CampEditView(BankMixin, EditPage):
    permission_required = "bloodbank.change_camp"
    page_title = _("Change a camp")
    active_menu, crumb = "bloodbank_camps", (_("Donation camps"), "bloodbank:camps")
    form_class = CampForm

    def row(self):
        return get_object_or_404(Camp.objects.all(), pk=self.kwargs["pk"])


class CampView(BankMixin, View):
    permission_required = "bloodbank.view_camp"
    active_menu, crumb = "bloodbank_camps", (_("Donation camps"), "bloodbank:camps")

    def get(self, request, pk):
        camp = get_object_or_404(Camp.objects.select_related("branch"), pk=pk)
        donations = list(camp.donations.select_related("donor"))
        by_group = {}
        for donation in donations:
            group = donation.blood_group or donation.donor.get_blood_group_display()
            by_group[group] = by_group.get(group, 0) + 1
        return self.page(
            "bloodbank/camp.html",
            {
                "camp": camp,
                "page_title": camp.name,
                "donations": donations,
                "by_group": sorted((str(group), count) for group, count in by_group.items()),
            },
        )


# ------------------------------------------------------------------- donations


class DonationTable(OfBranch, ServerSideDataTableView):
    model = Donation
    related = ("donor", "camp")
    permission_required = "bloodbank.view_donation"
    export_filename = "donations"
    default_order = ("-taken_at", "-pk")
    columns = [
        DataTableColumn("number", title=_("Bag")),
        DataTableColumn("taken_at", title=_("Taken"), searchable=False),
        DataTableColumn("donor", field="donor__full_name", title=_("Donor")),
        DataTableColumn("blood_group", title=_("Group")),
        DataTableColumn("volume", title=_("ml"), searchable=False),
        DataTableColumn("camp", field="camp__name", title=_("Camp")),
        badge_column(),
        open_column("bloodbank:donation"),
    ]

    def filter_queryset(self, queryset):
        show = self.request.GET.get("show")
        if show == "separate":
            return queryset.filter(
                units__isnull=True, status__in=[DonationStatus.TAKEN, DonationStatus.CLEAR]
            )
        return queryset.filter(status=show) if show in DonationStatus.values else queryset


class DonationListView(BankMixin, ListPage):
    permission_required = "bloodbank.view_donation"
    page_title = _("Donations")
    active_menu = "bloodbank_donations"
    table, data_url = DonationTable, "bloodbank:donations_data"
    filters = [
        ("", _("All")),
        ("taken", _("To test")),
        ("separate", _("To separate")),
        ("reactive", _("Reactive")),
    ]


class DonationView(BankMixin, ActionsView):
    permission_required = "bloodbank.view_donation"
    active_menu, crumb = "bloodbank_donations", (_("Donations"), "bloodbank:donations")
    template = "bloodbank/donation.html"
    ACTIONS = {
        "screen": ("bloodbank.add_screening", ScreeningForm, _("Results saved.")),
        "separate": ("bloodbank.add_bloodunit", SeparateForm, _("Separated.")),
        "discard": ("bloodbank.discard_bloodunit", ReasonForm, _("Discarded.")),
    }

    def find(self, pk):
        rows = Donation.objects.select_related("donor", "camp", "for_patient", "taken_by", "branch")
        return get_object_or_404(rows, pk=pk)

    def context(self, donation):
        args = self.form_args()
        units = list(donation.units.select_related("component"))
        unused = not units and donation.status in (DonationStatus.TAKEN, DonationStatus.CLEAR)
        return {
            "donation": donation,
            "page_title": donation.number,
            "screening": getattr(donation, "screening", None),
            "units": units,
            "can_screen": donation.status == DonationStatus.TAKEN,
            "unused": unused,
            "screen_form": ScreeningForm(**args),
            "separate_form": SeparateForm(**args),
            "discard_form": ReasonForm(**args),
        }

    def do_screen(self, donation, data):
        bank.screen(donation, actor=self.request.user, **data)

    def do_separate(self, donation, data):
        bank.separate(donation, **data)

    def do_discard(self, donation, data):
        bank.discard_donation(donation, **data)


class LabelsView(BankMixin, View):
    """One label for the bag, or one for each unit once it has been separated."""

    permission_required = "bloodbank.view_donation"

    def get(self, request, pk):
        donation = get_object_or_404(Donation.objects.all(), pk=pk)
        units = donation.units.select_related("component")
        labels = [
            self.label(
                unit.number,
                f"{unit.component} {unit.blood_group or _('NOT TESTED')}",
                _("%(ml)s ml, use before the end of %(day)s")
                % {"ml": unit.volume, "day": f"{unit.expires_on:%d %b %Y}"},
            )
            for unit in units
        ] or [
            self.label(
                donation.number,
                _("Whole bag, NOT TESTED"),
                f"{timezone.localtime(donation.taken_at):%d %b %Y, %H:%M}",
            )
        ]
        return self.page("inventory/print/labels.html", {"labels": labels, "page_title": _("Labels")})

    def label(self, code, title, note):
        return {"title": title, "code": code, "bars": barcode.bars(code), "note": note}


# ----------------------------------------------------------------------- stock


class UnitTable(OfBranch, ServerSideDataTableView):
    model = BloodUnit
    related = ("component",)
    permission_required = "bloodbank.view_bloodunit"
    export_filename = "blood-stock"
    default_order = ("expires_on", "pk")
    columns = [
        DataTableColumn("number", title=_("No.")),
        DataTableColumn("component", field="component__name", title=_("What")),
        DataTableColumn("blood_group", title=_("Group")),
        DataTableColumn("volume", title=_("ml"), searchable=False),
        DataTableColumn("expires_on", title=_("Use before the end of"), searchable=False),
        DataTableColumn("came_from", title=_("From")),
        badge_column(label=lambda unit: unit.state()),
        open_column("bloodbank:unit"),
    ]

    def filter_queryset(self, queryset):
        get = self.request.GET
        show = get.get("show") or ""
        if get.get("component", "").isdigit():
            queryset = queryset.filter(component_id=get["component"])
        if get.get("group") in BloodGroup.values:
            queryset = queryset.filter(blood_group=get["group"])
        picks = {
            "": queryset.in_the_fridge,
            "available": queryset.available,
            "expiring": queryset.expiring,
            "expired": queryset.expired,
        }
        if show in picks:
            return picks[show]()
        return queryset.filter(status=show) if show in UnitStatus.values else queryset


class UnitListView(BankMixin, ListPage):
    permission_required = "bloodbank.view_bloodunit"
    page_title = _("Blood stock")
    active_menu = "bloodbank_stock"
    table, data_url = UnitTable, "bloodbank:units_data"
    filters = [
        ("", _("In the fridge")),
        ("available", _("Available")),
        ("held", _("Held")),
        ("quarantine", _("Waiting for tests")),
        ("expiring", _("Expiring soon")),
        ("expired", _("Expired")),
        ("issued", _("Issued")),
        ("discarded", _("Discarded")),
    ]
    add = (_("Bring in from another bank"), "bloodbank:receive", "bloodbank.add_bloodunit")


class ReceiveView(BankMixin, FormPage):
    permission_required = "bloodbank.add_bloodunit"
    page_title = _("Blood from another bank")
    active_menu, crumb = "bloodbank_stock", (_("Blood stock"), "bloodbank:units")
    form_class, done = ReceiveForm, _("On the shelf.")
    intro = _("Only blood that comes with its test results. The other bank's label is the proof.")

    def save(self, form):
        return bank.receive_unit(form.save(commit=False), branch=self.branch())


class UnitView(BankMixin, ActionsView):
    permission_required = "bloodbank.view_bloodunit"
    active_menu, crumb = "bloodbank_stock", (_("Blood stock"), "bloodbank:units")
    template = "bloodbank/unit.html"
    ACTIONS = {"discard": ("bloodbank.discard_bloodunit", ReasonForm, _("Discarded."))}

    def find(self, pk):
        rows = BloodUnit.objects.select_related("component", "donation__donor", "branch", "discarded_by")
        return get_object_or_404(rows, pk=pk)

    def context(self, unit):
        return {
            "unit": unit,
            "page_title": unit.number,
            "matches": unit.matches.select_related("request__patient", "tested_by"),
            "issues": unit.issues.select_related("request__patient", "issued_by"),
            "discard_form": ReasonForm(**self.form_args()),
        }

    def do_discard(self, unit, data):
        bank.discard_unit(unit, actor=self.request.user, **data)


# -------------------------------------------------------------------- requests


class RequestTable(OfBranch, ServerSideDataTableView):
    model = BloodRequest
    related = ("patient", "component", "asked_by")
    permission_required = "bloodbank.view_bloodrequest"
    export_filename = "blood-requests"
    default_order = ("-asked_at", "-pk")
    columns = [
        DataTableColumn("number", title=_("No.")),
        DataTableColumn("asked_at", title=_("Asked"), searchable=False),
        DataTableColumn("patient", field="patient__full_name", title=_("Patient")),
        DataTableColumn("component", field="component__name", title=_("What")),
        DataTableColumn("units", title=_("Bags"), searchable=False),
        badge_column("urgency", _("How soon")),
        DataTableColumn("asked_by", field="asked_by__full_name", title=_("By")),
        badge_column(),
        open_column("bloodbank:request"),
    ]

    def filter_queryset(self, queryset):
        show = self.request.GET.get("show")
        if show == "mine":
            return queryset.filter(asked_by=self.request.user)
        return queryset.filter(status=show) if show in RequestStatus.values else queryset


class RequestListView(BankMixin, ListPage):
    permission_required = "bloodbank.view_bloodrequest"
    page_title = _("Blood requests")
    active_menu = "bloodbank_requests"
    table, data_url = RequestTable, "bloodbank:requests_data"
    filters = [("", _("All")), ("waiting", _("Waiting")), ("mine", _("Mine")), ("done", _("All given"))]
    add = (_("Ask for blood"), "bloodbank:request_add", "bloodbank.add_bloodrequest")


class AskView(BankMixin, FormPage):
    permission_required = "bloodbank.add_bloodrequest"
    page_title = _("Ask for blood")
    active_menu, crumb = "bloodbank_requests", (_("Blood requests"), "bloodbank:requests")
    form_class, save_label = AskForm, _("Send to the blood bank")
    done = _("The blood bank has it.")

    def initial(self):
        stay = self.request.GET.get("stay", "")
        admission = Admission.objects.filter(pk=stay).first() if stay.isdigit() else None
        return {"patient": admission.patient_id if admission else self.request.GET.get("patient")}

    def save(self, form):
        return bank.ask(branch=self.branch(), actor=self.request.user, **form.cleaned_data)


class RequestView(BankMixin, ActionsView):
    """The whole of one request: group, cross-match, hand over."""

    permission_required = "bloodbank.view_bloodrequest"
    active_menu, crumb = "bloodbank_requests", (_("Blood requests"), "bloodbank:requests")
    template = "bloodbank/request.html"
    ACTIONS = {
        "group": ("bloodbank.add_crossmatch", GroupForm, _("Group saved.")),
        "match": ("bloodbank.add_crossmatch", MatchForm, _("Cross-match saved.")),
        "shelf": ("bloodbank.add_bloodissue", ShelfForm, _("Issued.")),
        "issue": ("bloodbank.add_bloodissue", None, _("Issued.")),
        "release": ("bloodbank.add_crossmatch", None, _("Put back on the shelf.")),
        "cancel": ("bloodbank.change_bloodrequest", ReasonForm, _("Cancelled.")),
    }

    def find(self, pk):
        rows = BloodRequest.objects.select_related("patient", "component", "asked_by", "admission", "branch")
        return get_object_or_404(rows, pk=pk)

    def form(self, name, row, data=None):
        args = self.form_args()
        if name in ("match", "shelf"):
            args["units"] = bank.suitable_units(row)
        if name == "shelf":
            args["needs_reason"] = row.component.needs_match
        return self.ACTIONS[name][1](data, **args)

    def context(self, row):
        waiting = row.status == RequestStatus.WAITING
        needs_match = row.component.needs_match
        holding = list(row.matches.holding().select_related("unit__component"))
        still = row.units - row.given
        return {
            "row": row,
            "patient": row.patient,
            "page_title": row.number,
            "waiting": waiting,
            "still": still,
            "holding": holding,
            "offered": len(bank.suitable_units(row)) if waiting else 0,
            "needs_match": needs_match,
            "matches": row.matches.select_related("unit__component", "tested_by"),
            "issues": row.issues.select_related("unit__component", "issued_by"),
            "can_match": waiting and needs_match and row.group_tested_at and len(holding) < still,
            "can_shelf": waiting and (not needs_match or row.urgency == Urgency.EMERGENCY),
            "group_form": self.form("group", row),
            "match_form": self.form("match", row),
            "shelf_form": self.form("shelf", row),
            "cancel_form": self.form("cancel", row),
        }

    def do_group(self, row, data):
        bank.record_group(row, **data)

    def do_match(self, row, data):
        bank.cross_match(row, actor=self.request.user, **data)

    def _match(self, row, post):
        pk = post.get("match", "")
        return get_object_or_404(row.matches.all(), pk=pk if pk.isdigit() else 0)

    def do_issue(self, row, post):
        match, taken_by = self._match(row, post), post.get("taken_by", "")
        return redirect(
            bank.issue(row, match=match, taken_by=taken_by, actor=self.request.user).get_absolute_url()
        )

    def do_shelf(self, row, data):
        return redirect(bank.issue(row, actor=self.request.user, **data).get_absolute_url())

    def do_release(self, row, post):
        bank.release(self._match(row, post))

    def do_cancel(self, row, data):
        bank.cancel_request(row, **data)


# ---------------------------------------------------------------------- issues


class IssueTable(OfBranch, ServerSideDataTableView):
    model = BloodIssue
    related = ("unit__component", "request__patient")
    branch_field = "request__branch"
    permission_required = "bloodbank.view_bloodissue"
    export_filename = "blood-issued"
    default_order = ("-issued_at", "-pk")
    columns = [
        DataTableColumn("number", title=_("No.")),
        DataTableColumn("issued_at", title=_("Issued"), searchable=False),
        DataTableColumn("unit", field="unit__number", title=_("Unit")),
        DataTableColumn("component", field="unit__component__name", title=_("What")),
        DataTableColumn("group", field="unit__blood_group", title=_("Group")),
        DataTableColumn("patient", field="request__patient__full_name", title=_("Patient")),
        DataTableColumn("taken_by", title=_("Taken by")),
        badge_column(orderable=False),
        open_column("bloodbank:issue"),
    ]

    def filter_queryset(self, queryset):
        show = self.request.GET.get("show")
        if show == "reaction":
            return queryset.filter(reaction_at__isnull=False)
        if show == "returned":
            return queryset.filter(returned_at__isnull=False)
        return queryset.exclude(unmatched_reason="") if show == "unmatched" else queryset


class IssueListView(BankMixin, ListPage):
    permission_required = "bloodbank.view_bloodissue"
    page_title = _("Blood issued")
    active_menu = "bloodbank_issues"
    table, data_url = IssueTable, "bloodbank:issues_data"
    filters = [
        ("", _("All")),
        ("reaction", _("Reactions")),
        ("returned", _("Brought back")),
        ("unmatched", _("Without a cross-match")),
    ]


def _issue(pk):
    rows = BloodIssue.objects.select_related(
        "unit__component",
        "unit__donation",
        "request__patient",
        "request__component",
        "match__tested_by",
        "issued_by",
        "returned_by",
        "reaction_by",
    )
    return get_object_or_404(rows, pk=pk)


class IssueView(BankMixin, ActionsView):
    permission_required = "bloodbank.view_bloodissue"
    active_menu, crumb = "bloodbank_issues", (_("Blood issued"), "bloodbank:issues")
    template = "bloodbank/issue.html"
    ACTIONS = {
        "back": ("bloodbank.change_bloodissue", BringBackForm, _("Taken back.")),
        "reaction": ("bloodbank.report_bloodissue", ReactionForm, _("Reported to the blood bank.")),
    }

    def find(self, pk):
        return _issue(pk)

    def context(self, issue):
        return {
            "issue": issue,
            "row": issue.request,
            "page_title": issue.number,
            "back_hint": _("A bag out for more than %(m)s minutes is discarded.") % {"m": RETURN_MINUTES},
            "back_form": BringBackForm(**self.form_args()),
            "reaction_form": ReactionForm(**self.form_args()),
        }

    def do_back(self, issue, data):
        bank.bring_back(issue, actor=self.request.user, **data)

    def do_reaction(self, issue, data):
        bank.report_reaction(issue, actor=self.request.user, **data)


class IssuePrintView(BankMixin, View):
    """The slip that goes with the bag, checked at the bedside."""

    permission_required = "bloodbank.view_bloodissue"

    def get(self, request, pk):
        issue = _issue(pk)
        return self.page(
            "bloodbank/print/issue.html",
            {
                "issue": issue,
                "row": issue.request,
                "bars": barcode.bars(issue.unit.number),
                "page_title": issue.number,
            },
        )
