"""The pages a patient sees.

Every page works out the hospital from the address, then who is signed in to *that* hospital,
then whose records they may open. A record that is not one of those is not found, rather than
refused: "you may not see this" already says that it exists.
"""

import io
from base64 import b64encode
from datetime import timedelta

from django.conf import settings as django_settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters
from django.views.generic import View

from apps.appointments import services as booking
from apps.appointments.models import Appointment, AppointmentSource, AppointmentStatus
from apps.appointments.slots import slots_for
from apps.billing.models import Bill, Receipt
from apps.billing.views import bill_sheet
from apps.core.events import announce
from apps.core.tenancy import tenant_context
from apps.core.throttle import address_of, allow
from apps.emr.models import Prescription
from apps.emr.views import prescription_sheet
from apps.lab.models import LabOrder
from apps.lab.views import report_sheet as lab_sheet
from apps.notifications.models import ContactChoice
from apps.radiology.models import ImagingStudy
from apps.radiology.views import report_sheet as imaging_sheet
from apps.radiology.views import verify_url
from apps.staff.models import Availability, Doctor
from apps.tenants.models import Tenant, TenantDomain

from . import accounts, gateways, paying, session
from .forms import (
    AddressForm,
    ChoicesForm,
    ClaimForm,
    CodeForm,
    ForgotForm,
    InviteCodeForm,
    InvitedJoinForm,
    JoinForm,
    NewPatientForm,
    PasswordForm,
    ResetForm,
    SignInForm,
)
from .models import OnlinePayment

not_atomic = method_decorator(transaction.non_atomic_requests, name="dispatch")


def is_sold(tenant):
    """Closed where the plan leaves it out. A hospital with no plan on file is not stopped."""
    return tenant.includes("portal")


class RootView(View):
    """/portal/ on a hospital's own address goes to its portal. Anywhere else it cannot know."""

    def get(self, request):
        tenant = self.whose(request.get_host().split(":")[0].lower())
        if tenant is None:
            return render(request, "portal/which.html", status=404)
        return redirect("portal:home", slug=tenant.slug)

    def whose(self, host):
        found = TenantDomain.objects.filter(hostname=host, is_verified=True).first()
        if found is not None:
            return found.tenant
        base = f".{django_settings.BASE_DOMAIN}"
        if django_settings.TENANT_SUBDOMAINS_ENABLED and host.endswith(base):
            return Tenant.objects.filter(slug=host.removesuffix(base)).first()
        return None


@method_decorator(never_cache, name="dispatch")
class PortalView(View):
    #: True for a page that needs nobody signed in.
    open = False
    page_title = ""
    here = ""
    #: Whether it may be posted to when the hospital's subscription has run out.
    when_read_only = False

    def dispatch(self, request, *args, slug, **kwargs):
        self.kwargs.pop("slug", None)
        self.tenant = get_object_or_404(Tenant, slug=slug)
        # What follows is this hospital's, whoever else is signed in on the same computer.
        request.tenant, request.branch = self.tenant, None
        with tenant_context(self.tenant):
            self.setting = accounts.settings()
            if not self.setting.is_open or self.tenant.is_locked or not is_sold(self.tenant):
                return render(request, "portal/closed.html", status=404)
            if request.method == "POST" and self.tenant.is_read_only and not self.when_read_only:
                messages.error(request, _("This cannot be done online just now. Please ring the hospital."))
                return self.go("home")
            self.account = session.current(request, self.tenant)
            if self.account is None and not self.open:
                return self.go("sign_in")
            if self.account is not None:
                self.links = list(self.account.links.standing().select_related("patient"))
                self.link = next(
                    (link for link in self.links if link.patient_id == session.chosen(request)),
                    next((link for link in self.links if link.is_self), next(iter(self.links), None)),
                )
                self.patient = self.link.patient if self.link else None
            return super().dispatch(request, *args, **kwargs)

    def go(self, name, *args):
        return redirect(self.url(name, *args))

    def url(self, name, *args):
        return reverse(f"portal:{name}", args=[self.tenant.slug, *args])

    @property
    def patients(self):
        return [link.patient for link in self.links]

    def page(self, template, context=None, status=200):
        signed_in = self.account is not None
        shared = {
            "slug": self.tenant.slug,
            "portal": self.setting,
            "account": self.account,
            "links": self.links if signed_in else [],
            "person": self.patient if signed_in else None,
            "page_title": self.page_title,
            "here": self.here,
        }
        return render(self.request, template, {**shared, **(context or {})}, status=status)


class PersonView(PortalView):
    """A page about one patient. Somebody with nobody's records yet is sent to add them."""

    def get(self, request, *args, **kwargs):
        if self.patient is None:
            return self.go("people")
        return self.show(request, *args, **kwargs)


# ---------------------------------------------------------------- getting in


@method_decorator(sensitive_post_parameters(), name="dispatch")
class FormView(PortalView):
    """One form and one button."""

    open = True
    when_read_only = True
    form_class = None
    template = "portal/form.html"
    button = _("Go on")
    intro = ""

    def get(self, request, *args, **kwargs):
        if self.account is not None:
            return self.go("home")
        return self.respond(self.form_class())

    def respond(self, form, status=200):
        return self.page(self.template, {"form": form, "button": self.button, "intro": self.intro}, status)

    def post(self, request, *args, **kwargs):
        form = self.form_class(request.POST)
        if form.is_valid():
            try:
                return self.save(form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
        return self.respond(form, 400)

    def enter(self, account):
        session.sign_in(self.request, account)
        return self.go("home")


class SignInView(FormView):
    form_class = SignInForm
    template = "portal/sign_in.html"
    page_title = _("Sign in")
    button = _("Sign in")

    def save(self, data):
        return self.enter(accounts.sign_in(**data, address=address_of(self.request)))


@not_atomic
class JoinView(FormView):
    page_title = _("Make an account")
    button = _("Send me a code")

    @property
    def form_class(self):
        return JoinForm if self.setting.allow_joining else InvitedJoinForm

    def save(self, data):
        if not self.setting.allow_joining:
            accounts.check_invite(data.pop("invite"), address=address_of(self.request))
        token = accounts.ask_to_join(**data, address=address_of(self.request))
        return self.go("join_code", token)


class JoinCodeView(FormView):
    form_class = CodeForm
    page_title = _("Type the code")
    intro = _(
        "It can take a minute to come, and works for ten. If nothing comes, you may have an account already: "
        "go back and sign in."
    )

    def save(self, data):
        account = accounts.join(self.kwargs["token"], data["code"])
        session.sign_in(self.request, account)
        return self.go("people")


@not_atomic
class ForgotView(FormView):
    form_class = ForgotForm
    page_title = _("A new password")
    button = _("Send me a code")

    def save(self, data):
        token = accounts.ask_to_reset(**data, address=address_of(self.request))
        return self.go("reset", token)


class ResetView(FormView):
    form_class = ResetForm
    page_title = _("A new password")
    intro = _("If there is an account with that, a code is on its way. It works for ten minutes.")

    def save(self, data):
        return self.enter(accounts.reset_password(self.kwargs["token"], data["code"], data["password"]))


class SignOutView(PortalView):
    open = True
    when_read_only = True

    def post(self, request):
        session.sign_out(request)
        messages.success(request, _("You are signed out."))
        return self.go("sign_in")


# ----------------------------------------------------------- whose records


class PeopleView(PortalView):
    page_title = _("Whose records")
    here = "people"

    ACTIONS = {
        "invite": (InviteCodeForm, accounts.use_invite),
        "claim": (ClaimForm, accounts.claim),
        "new": (NewPatientForm, accounts.register),
    }

    def get(self, request):
        return self.respond()

    def respond(self, status=200, **forms):
        mine = any(link.is_self for link in self.links)
        first = {"relation": "child" if mine else "self"}
        name = "" if mine else self.account.full_name
        context = {
            "invite_form": InviteCodeForm(auto_id="invite_%s"),
            "claim_form": ClaimForm(initial=first, auto_id="claim_%s"),
            "new_form": NewPatientForm(initial={**first, "full_name": name}, auto_id="new_%s"),
        }
        return self.page("portal/people.html", {**context, **forms}, status)

    def post(self, request):
        action = request.POST.get("action")
        if action == "choose":
            wanted = request.POST.get("patient")
            link = next((row for row in self.links if str(row.patient_id) == wanted), None)
            if link is None:
                raise Http404
            session.choose(request, link.patient_id)
            return self.go("home")
        if action not in self.ACTIONS:
            raise Http404
        form_class, work = self.ACTIONS[action]
        form = form_class(request.POST, auto_id=f"{action}_%s")
        if form.is_valid():
            try:
                link = work(self.account, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                session.choose(request, link.patient_id)
                messages.success(
                    request, _("You can now see the records of %(name)s.") % {"name": link.patient.full_name}
                )
                return self.go("home")
        return self.respond(400, **{f"{action}_form": form, "opened": action})


class HomeView(PersonView):
    page_title = _("Home")
    here = "home"

    def show(self, request):
        person = self.patient
        coming = Appointment.objects.upcoming().filter(patient=person)
        return self.page(
            "portal/home.html",
            {
                "coming": coming.select_related("doctor__user", "branch")[:3],
                "papers": papers_of(person, self.setting)[:5],
                "owed": list(paying.owed([person])[:5]),
            },
        )


# ---------------------------------------------------------------- appointments


def listed_doctors():
    return (
        Doctor.objects.bookable()
        .filter(show_on_website=True, user__is_active=True)
        .select_related("user", "department")
        .order_by("department__name", "user__full_name")
    )


class BookView(PersonView):
    page_title = _("Book an appointment")
    here = "visits"

    def show(self, request):
        if not self.setting.allow_booking:
            messages.error(request, _("Please ring the hospital to book."))
            return self.go("visits")
        return self.page("portal/doctors.html", {"doctors": listed_doctors()})


class BookDoctorView(PersonView):
    page_title = _("Choose a time")
    here = "visits"

    def find(self):
        if not self.setting.allow_booking:
            raise Http404
        return get_object_or_404(listed_doctors(), pk=self.kwargs["pk"])

    def sessions(self, doctor):
        rows = Availability.objects.active().filter(doctor=doctor, branch__in=self.branches())
        return list(rows.select_related("branch"))

    def branches(self):
        from apps.masters.models import Branch

        return Branch.objects.usable()

    def days(self, doctor):
        """The days this doctor has a clinic, without working out every slot of every one."""
        sessions, today = self.sessions(doctor), timezone.localdate()
        days = [today + timedelta(days=n) for n in range(self.setting.days_ahead + 1)]
        return [
            day for day in days if any(s.weekday == day.weekday() and s.applies_on(day) for s in sessions)
        ]

    def slots(self, doctor, day):
        branches, found = {row.pk: row.branch for row in self.sessions(doctor)}, []
        for slot in slots_for(doctor, day, include_full=False):
            slot.branch = branches.get(slot.availability_id)
            if slot.branch is not None:
                found.append(slot)
        return found

    def show(self, request, pk, error="", status=200):
        doctor = self.find()
        days = self.days(doctor)
        day = _a_day(request.POST.get("day") or request.GET.get("day"))
        if day not in days:
            # The first one with room, so nobody has to hunt through full days for it.
            day = next((d for d in days[:21] if self.slots(doctor, d)), days[0] if days else None)
        slots = self.slots(doctor, day) if day else []
        context = {
            "doctor": doctor,
            "days": days,
            "day": day,
            "slots": slots,
            "branches": len({slot.branch.pk for slot in slots}) > 1,
            "fee": doctor.fee_for(booking.visit_kind_for(self.patient, doctor)),
            "error": error,
        }
        return self.page("portal/times.html", context, status)

    def post(self, request, pk):
        if self.patient is None:
            return self.go("people")
        doctor, start = self.find(), _a_moment(request.POST.get("start"))
        try:
            appointment = self.book(doctor, start, request.POST.get("reason", ""))
        except ValidationError as exc:
            return self.show(request, pk, error=" ".join(exc.messages), status=400)
        messages.success(request, _("Booked with %(doctor)s.") % {"doctor": appointment.doctor.display_name})
        return self.go("visits")

    def book(self, doctor, start, reason):
        person = self.patient
        if person.is_deceased:
            raise accounts.PortalError(_("Please ring the hospital."))
        day = timezone.localtime(start).date() if start else None
        if day is None or day not in self.days(doctor):
            raise accounts.PortalError(_("Choose one of the times shown."))
        slot = next((slot for slot in self.slots(doctor, day) if slot.start == start), None)
        if slot is None:
            raise accounts.PortalError(_("Somebody has just taken that time. Choose another."))
        waiting = Appointment.objects.upcoming().filter(patient=person).count()
        if waiting >= self.setting.most_open:
            raise accounts.PortalError(
                _("There are %(n)s appointments waiting already. Cancel one, or ring us.") % {"n": waiting}
            )
        appointment = booking.book(
            tenant=self.tenant,
            patient=person,
            doctor=doctor,
            branch=slot.branch,
            start_at=start,
            source=AppointmentSource.ONLINE,
            reason=reason.strip()[:200],
        )
        announce("booked_online", appointment)
        return appointment


def _a_day(text):
    try:
        return parse_date(text or "")
    except ValueError:
        return None


def _a_moment(text):
    try:
        when = parse_datetime(text or "")
    except ValueError:
        return None
    return timezone.make_aware(when) if when is not None and timezone.is_naive(when) else when


class VisitsView(PersonView):
    page_title = _("Appointments")
    here = "visits"

    def show(self, request):
        rows = Appointment.objects.filter(patient=self.patient).select_related("doctor__user", "branch")
        coming = list(rows.upcoming())
        for row in coming:
            row.can_cancel = self.may_cancel(row)
        before = rows.exclude(pk__in=[row.pk for row in coming]).order_by("-start_at")[:20]
        return self.page("portal/visits.html", {"coming": coming, "before": before})

    def may_cancel(self, row):
        early = row.start_at - timedelta(hours=self.setting.cancel_hours) > timezone.now()
        return early and row.status in (AppointmentStatus.BOOKED, AppointmentStatus.CONFIRMED)

    def post(self, request):
        wanted = request.POST.get("appointment") or ""
        row = get_object_or_404(
            Appointment, pk=int(wanted) if wanted.isdecimal() else 0, patient__in=self.patients
        )
        if not self.may_cancel(row):
            messages.error(request, _("It is too late to cancel that online. Please ring us."))
        else:
            try:
                booking.cancel(row, reason=str(_("Cancelled online")))
            except ValidationError as exc:
                messages.error(request, " ".join(exc.messages))
            else:
                messages.success(request, _("Cancelled."))
        return self.go("visits")


# -------------------------------------------------------------------- papers


def papers_of(person, setting):
    """Everything on paper that is finished, newest first."""

    def paper(kind, label, row, when, held=False):
        return {"kind": kind, "label": label, "row": row, "when": when, "held": held}

    def held(row):
        return row.has_critical and not setting.show_critical

    prescriptions = Prescription.objects.filter(patient=person).select_related("doctor__user")
    orders = LabOrder.objects.released().filter(patient=person).select_related("doctor__user")
    studies = ImagingStudy.objects.reported().filter(patient=person, report__isnull=False)
    found = [paper("prescription", _("Prescription"), row, row.written_at) for row in prescriptions[:50]]
    found += [
        paper("lab", _("Laboratory report"), row, row.released_at, held(row))
        for row in orders.prefetch_related("results").order_by("-released_at")[:50]
    ]
    found += [
        paper("imaging", row.procedure.name, row, row.reported_at, held(row))
        for row in studies.select_related("doctor__user", "procedure", "report").order_by("-reported_at")[:50]
    ]
    return sorted(found, key=lambda row: row["when"], reverse=True)


class PapersView(PersonView):
    page_title = _("Reports and prescriptions")
    here = "papers"

    def show(self, request):
        return self.page("portal/papers.html", {"papers": papers_of(self.patient, self.setting)})


class PaperView(PortalView):
    """One printed sheet: the very one the hospital prints."""

    def find(self, queryset):
        return get_object_or_404(queryset, pk=self.kwargs["pk"], patient__in=self.patients)

    def ring_us(self):
        return self.page("portal/held.html", {"page_title": _("Please ring us about this report")})


class PrescriptionView(PaperView):
    def get(self, request, pk):
        row = self.find(Prescription.objects.select_related("patient", "doctor__user", "consultation"))
        return self.page("emr/print/prescription.html", {**prescription_sheet(row), "page_title": str(row)})


def _qr(url):
    """Drawn into the page itself, so there is no second address to guard."""
    import qrcode
    import qrcode.image.svg

    buffer = io.BytesIO()
    qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2).save(buffer)
    return f"data:image/svg+xml;base64,{b64encode(buffer.getvalue()).decode()}"


class LabView(PaperView):
    def get(self, request, pk):
        row = self.find(LabOrder.objects.released().select_related("patient", "doctor__user", "branch"))
        if row.has_critical and not self.setting.show_critical:
            return self.ring_us()
        sheet = lab_sheet(row, request)
        extra = {"qr_url": _qr(sheet["verify_url"])} if sheet["verify_url"] else {}
        return self.page("lab/print/report.html", {**sheet, **extra, "page_title": row.number})


class ImagingView(PaperView):
    def get(self, request, pk):
        row = self.find(
            ImagingStudy.objects.reported()
            .filter(report__isnull=False)
            .select_related("patient", "doctor__user", "procedure__modality", "report", "branch")
        )
        if row.has_critical and not self.setting.show_critical:
            return self.ring_us()
        extra = {"qr_url": _qr(verify_url(row, request))} if row.verify_token else {}
        return self.page("radiology/print/report.html", {**imaging_sheet(row), **extra})


# --------------------------------------------------------------------- money


class BillsView(PersonView):
    page_title = _("Bills")
    here = "bills"

    def show(self, request):
        bills = Bill.objects.issued().filter(patient=self.patient).order_by("-issued_at")[:50]
        receipts = Receipt.objects.standing().filter(patient=self.patient)[:50]
        return self.page("portal/bills.html", {"bills": bills, "receipts": receipts})


class BillView(PaperView):
    def get(self, request, pk):
        row = self.find(Bill.objects.issued().select_related("patient", "admission", "issued_by"))
        return self.page("billing/print/bill.html", bill_sheet(row))


class ReceiptView(PaperView):
    def get(self, request, pk):
        row = self.find(
            Receipt.objects.standing().select_related("patient", "bill").prefetch_related("parts__mode")
        )
        return self.page("billing/print/receipt.html", {"receipt": row, "page_title": row.number})


@not_atomic
class PayView(PaperView):
    """Off to the payment company. The figure is the bill's, never one that was posted."""

    def post(self, request, pk):
        bill = self.find(Bill.objects.issued())

        def back(payment):
            return request.build_absolute_uri(self.url("back", payment.reference))

        if not allow(f"portal-pay:{self.account.pk}", times=10, seconds=600):
            messages.error(request, _("Too many tries. Wait ten minutes."))
            return self.go("bills")
        try:
            return redirect(paying.start(account=self.account, bill=bill, back=back))
        except gateways.PaymentError as exc:
            messages.error(request, str(exc))
            return self.go("bills")


@method_decorator(csrf_exempt, name="dispatch")
@not_atomic
class BackView(View):
    """Where the payment company sends people, and where it tells us itself.

    Anybody can open this address, and it does not matter: all it does is make us ask the
    company. It needs nobody signed in, because the company posts here from its own site and
    the browser keeps our cookie to itself when it does.
    """

    def dispatch(self, request, slug, reference):
        if request.method not in ("GET", "POST"):
            return HttpResponse(status=405)
        tenant = get_object_or_404(Tenant, slug=slug)
        with tenant_context(tenant):
            payment = get_object_or_404(OnlinePayment, reference=reference)
            if allow(f"portal-back:{payment.pk}", times=20, seconds=600):
                try:
                    paying.settle(payment)
                except gateways.PaymentError:
                    pass  # it stays open, and the timed job asks again
        if request.GET.get("ipn"):
            return HttpResponse("ok", content_type="text/plain")
        return redirect("portal:payment", slug, reference)


class PaymentView(PortalView):
    page_title = _("Your payment")
    here = "bills"

    def get(self, request, reference):
        payment = get_object_or_404(
            OnlinePayment.objects.select_related("bill", "receipt", "patient"),
            reference=reference,
            patient__in=self.patients,
        )
        return self.page("portal/payment.html", {"payment": payment})


# ----------------------------------------------------------------------- them


@method_decorator(sensitive_post_parameters(), name="dispatch")
class MeView(PortalView):
    page_title = _("My details")
    here = "me"

    def forms(self, name="", data=None):
        """Every form on the page, with what was posted in the one it was posted from."""

        def given(form):
            return data if name == form else None

        found = {"password": PasswordForm(given("password"), auto_id="password_%s")}
        if self.patient is not None:
            choice = ContactChoice.objects.filter(patient=self.patient).first()
            choice = choice or ContactChoice(tenant=self.tenant, patient=self.patient)
            found["address"] = AddressForm(
                given("address"), instance=self.patient, auto_id="address_%s", tenant=self.tenant
            )
            found["choices"] = ChoicesForm(
                given("choices"), instance=choice, auto_id="choices_%s", tenant=self.tenant
            )
        return found

    def respond(self, forms, status=200):
        return self.page("portal/me.html", {f"{name}_form": form for name, form in forms.items()}, status)

    def get(self, request):
        return self.respond(self.forms())

    def post(self, request):
        name = request.POST.get("action") or ""
        forms = self.forms(name, request.POST)
        form = forms.get(name)
        if form is None:
            raise Http404
        if form.is_valid():
            try:
                if name == "password":
                    self.change_password(form.cleaned_data)
                else:
                    form.save()
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, _("Saved."))
                return self.go("me")
        return self.respond(forms, 400)

    def change_password(self, data):
        if not allow(f"portal-password:{self.account.pk}", times=8, seconds=900):
            raise accounts.PortalError(accounts.TOO_MANY)
        if not self.account.check_password(data["old"]):
            raise accounts.PortalError(_("That is not your password now."))
        accounts.change_password(self.account, data["password"])
        session.sign_in(self.request, self.account)
