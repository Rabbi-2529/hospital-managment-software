"""The full-screen till (POS) and its cash register.

The register is the billing counter shift: one drawer, whichever screen the money came in
on. A medicine shop, which has no billing pages, opens and closes it here.
"""

import json

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.generic import TemplateView, View

from apps.billing import cash
from apps.billing.forms import CashMoveForm, CloseShiftForm, OpenShiftForm
from apps.billing.models import CashShift
from apps.core.mixins import DashboardPermissionMixin
from apps.masters.models import DiscountReason

from . import customers, till
from .models import HeldCart, Sale
from .views import StoreMixin

#: Bump to make every till throw away its kept copy of the page and its files.
WORKER_VERSION = "1"

#: Receipt widths a till printer takes, and the office printer.
RECEIPT_SIZES = ("58", "80", "a4")


def _said(exc):
    return " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)


def _json(request):
    try:
        return json.loads(request.body or b"{}")
    except ValueError:
        return {}


class TillMixin(StoreMixin):
    permission_required = "pharmacy.add_sale"


class TillView(TillMixin, View):
    """The whole screen is the till: no menu, room for the basket."""

    page_title = _("Till")
    active_menu = "pharmacy_till"

    def get(self, request):
        shift = cash.current_shift(request.user)
        context = {
            "store": self.store,
            "stores": self.stores,
            "page_title": self.page_title,
            "shift": shift,
            "can_quote": request.user.has_perm("pharmacy.add_quotation"),
            "can_add_customer": request.user.has_perm("pharmacy.add_customer"),
            "settings": {
                "vat": str(self.store.vat_percent),
                "roundTo": str(self.store.round_to),
                "modes": [
                    {"id": m.pk, "name": m.name, "kind": m.kind, "reference": m.needs_reference}
                    for m in till.modes()
                ],
                "reasons": [
                    {"id": r.pk, "name": r.name, "max": str(r.max_percent)}
                    for r in DiscountReason.objects.active()
                ],
                "urls": {
                    "search": reverse("pharmacy:till_search"),
                    "sell": reverse("pharmacy:till_sell"),
                    "hold": reverse("pharmacy:till_hold"),
                    "held": reverse("pharmacy:till_held"),
                    "receipt": reverse("pharmacy:sale_print", kwargs={"pk": 0}),
                    "customers": reverse("pharmacy:till_customers"),
                    "quote": reverse("pharmacy:till_quote"),
                    "text": reverse("pharmacy:till_text"),
                    "newCustomer": reverse("pharmacy:customer_add"),
                    "copy": reverse("pharmacy:till_copy"),
                    "sync": reverse("pharmacy:till_sync"),
                    "worker": reverse("pharmacy:till_worker"),
                },
                "user": request.user.pk,
                "tenant": request.tenant.pk,
                "offlineBatch": till.OFFLINE_BATCH,
                "pointValue": str(self.store.point_value),
                "storeName": str(self.store),
                "who": request.user.full_name,
                "canText": True,
                "store": self.store.pk,
            },
        }
        return render(request, "pharmacy/till.html", context)


class TillSearchView(TillMixin, View):
    def get(self, request):
        term = request.GET.get("q", "")
        quotation = customers.scanned_quotation(term)
        if quotation is not None:
            return JsonResponse({"quotation": _quotation(quotation, self.store)})
        rows = till.search(self.store, term) if term.strip() else till.best_sellers(self.store)
        return JsonResponse({"results": rows, "best": not term.strip()})


class TillSellView(TillMixin, View):
    def post(self, request):
        try:
            sale = till.ring_up(self.store, _json(request), actor=request.user)
        except ValidationError as exc:
            return JsonResponse({"error": _said(exc)}, status=400)
        return JsonResponse(
            {
                "sale": sale.pk,
                "number": sale.number,
                "total": str(sale.total),
                "change": str(sale.change) if sale.change is not None else "",
                "phone": sale.customer_phone,
                "earned": sale.points_earned,
                "due": str(sale.due),
            }
        )


class TillCopyView(TillMixin, View):
    """Everything the till needs to go on selling when the line goes."""

    def get(self, request):
        return JsonResponse(till.offline_copy(self.store))


class TillSyncView(TillMixin, View):
    """What the till sold without internet, sent now the line is back."""

    def post(self, request):
        return JsonResponse(
            {"results": till.take_offline(self.store, _json(request).get("sales"), actor=request.user)}
        )


@method_decorator(never_cache, name="dispatch")
class TillWorkerView(TillMixin, View):
    """The script that keeps the till's page and files on this computer.

    Served from under the till, so it looks after the till and nothing else; it changes when
    the app does, so an old copy never outlives a new version.
    """

    def get(self, request):
        response = render(
            request,
            "pharmacy/till_worker.js",
            {"version": WORKER_VERSION, "till": reverse("pharmacy:till"), "static_url": settings.STATIC_URL},
            content_type="application/javascript",
        )
        response["Service-Worker-Allowed"] = reverse("pharmacy:till")
        return response


def _quotation(quotation, store):
    """A scanned quotation, ready for the till to load, or the reason it cannot be."""
    problem = ""
    if quotation.sale_id:
        problem = _("Quotation %(number)s was sold already.") % {"number": quotation.number}
    elif quotation.is_expired:
        problem = _("Quotation %(number)s ran out on %(day)s.") % {
            "number": quotation.number,
            "day": f"{quotation.valid_until:%d %b %Y}",
        }
    elif quotation.store_id != store.pk:
        problem = _("Quotation %(number)s was made at %(store)s.") % {
            "number": quotation.number,
            "store": quotation.store,
        }
    return {
        "id": quotation.pk,
        "number": quotation.number,
        "problem": str(problem),
        "name": quotation.customer_name,
        "phone": quotation.customer_phone,
        "customer": customers.as_row(quotation.customer, store) if quotation.customer_id else None,
        "lines": [] if problem else till.expand(quotation.lines, store),
    }


class TillCustomersView(TillMixin, View):
    """Customers matching what was typed, with their account as the till needs it."""

    def get(self, request):
        found = customers.find(request.GET.get("q", ""))
        return JsonResponse({"results": [customers.as_row(customer, self.store) for customer in found]})


class TillQuoteView(TillMixin, View):
    permission_required = "pharmacy.add_quotation"

    def post(self, request):
        try:
            quotation = customers.quote(self.store, _json(request), actor=request.user)
        except ValidationError as exc:
            return JsonResponse({"error": _said(exc)}, status=400)
        return JsonResponse(
            {
                "quotation": quotation.pk,
                "number": quotation.number,
                "print": reverse("pharmacy:quotation_print", args=[quotation.pk]),
            }
        )


class TillTextView(TillMixin, View):
    """Send the customer the link to their bill by SMS."""

    def post(self, request):
        data = _json(request)
        sale = get_object_or_404(Sale, pk=data.get("sale"), store=self.store)
        try:
            message = customers.text_receipt(sale, request, phone=str(data.get("phone") or ""))
        except ValidationError as exc:
            return JsonResponse({"error": _said(exc)}, status=400)
        said = message.get_state_display()
        if message.error:
            said = f"{said}: {message.error}"
        return JsonResponse({"state": message.state, "said": str(said)})


class TillHoldView(TillMixin, View):
    def post(self, request):
        try:
            cart = till.hold(self.store, _json(request), actor=request.user)
        except ValidationError as exc:
            return JsonResponse({"error": _said(exc)}, status=400)
        return JsonResponse({"held": cart.pk})


class TillHeldView(TillMixin, View):
    """Baskets put aside at this store: GET lists them, POST takes one back."""

    def get(self, request):
        carts = HeldCart.objects.filter(store=self.store).select_related("held_by")[:30]
        return JsonResponse(
            {
                "held": [
                    {
                        "id": cart.pk,
                        "label": str(cart),
                        "lines": len(cart.lines),
                        "by": cart.held_by.full_name if cart.held_by else "",
                        "at": f"{timezone.localtime(cart.held_at):%H:%M}",
                    }
                    for cart in carts
                ]
            }
        )

    def post(self, request):
        cart = get_object_or_404(HeldCart, pk=request.POST.get("cart"), store=self.store)
        return JsonResponse({"lines": till.recall(cart, self.store)})


# -------------------------------------------------------------------- register


class RegisterView(StoreMixin, View):
    """Open the drawer with a float, take cash in or out, count it and close."""

    permission_required = "pharmacy.add_sale"
    page_title = _("Cash register")
    active_menu = "pharmacy_register"

    def get(self, request):
        return self.respond()

    def respond(self, forms=None, status=200):
        shift = cash.current_shift(request_user := self.request.user)
        forms = forms or {}
        context = {"counter": shift, "recent": CashShift.objects.filter(user=request_user)[:8]}
        if shift is None:
            last = context["recent"][0] if context["recent"] else None
            initial = {"counter": last.counter if last else self.store.name}
            context["open_form"] = forms.get("open") or OpenShiftForm(initial=initial, **self.form_args())
        else:
            context |= {
                "figures": cash.shift_figures(shift),
                "till": till.figures(shift),
                "move_form": forms.get("move") or CashMoveForm(**self.form_args()),
                "close_form": forms.get("close") or CloseShiftForm(**self.form_args()),
            }
        return self.page("pharmacy/register.html", context, status=status)

    def post(self, request):
        action = request.POST.get("action")
        shift = cash.current_shift(request.user)
        form_class = {"open": OpenShiftForm, "move": CashMoveForm, "close": CloseShiftForm}.get(action)
        if form_class is None or (action == "open") != (shift is None):
            return redirect("pharmacy:register")
        form = form_class(request.POST, **self.form_args())
        if form.is_valid():
            data = form.cleaned_data
            try:
                if action == "open":
                    cash.open_shift(user=request.user, branch=self.store.branch, **data)
                    messages.success(request, _("The register is open."))
                    return redirect("pharmacy:till")
                if action == "move":
                    amount = data["amount"] if data["way"] == CashMoveForm.IN else -data["amount"]
                    cash.move_cash(shift, amount=amount, reason=data["reason"], actor=request.user)
                    messages.success(request, _("Written down."))
                    return redirect("pharmacy:register")
                closed = cash.close_shift(shift, actor=request.user, **data)
                messages.success(request, _("The register is closed."))
                return redirect("pharmacy:register_report", pk=closed.pk)
            except ValidationError as exc:
                form.add_error(None, exc)
        return self.respond({action: form}, status=400)

    def form_args(self):
        return {"tenant": self.request.tenant}


class RegisterReportView(DashboardPermissionMixin, TemplateView):
    """The register's report: an X while it is open, the Z once it is counted and closed."""

    template_name = "pharmacy/print/register.html"
    permission_required = "pharmacy.add_sale"

    def get_context_data(self, **kwargs):
        shift = get_object_or_404(CashShift.objects.select_related("user", "branch"), pk=self.kwargs["pk"])
        user = self.request.user
        if shift.user_id != user.pk and not user.has_perm("pharmacy.report_sale"):
            raise PermissionDenied
        return {
            **super().get_context_data(**kwargs),
            "counter": shift,
            "till": till.figures(shift),
            "figures": cash.shift_figures(shift),
            "moves": list(shift.moves.all()),
            "page_title": shift.number,
        }
