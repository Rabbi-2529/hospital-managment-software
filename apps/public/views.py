"""The public website: marketing pages, signup, onboarding.

Everything here is anonymous and outside any hospital, so these views must not use
`DashboardMixin` -- there is no tenant and no sidebar. The branding they show is the
platform's own, which is what `apps.branding` falls back to when no tenant is active.
"""

import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.core.mail import send_mail
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.generic import CreateView, FormView, TemplateView

from apps.branding.services import resolve_branding
from apps.licensing.state import LicenceLimit
from apps.platform.models import PlatformIdentity
from apps.subscriptions.features import MODULES
from apps.subscriptions.models import Plan
from apps.tenants.services import SlugUnavailable, provision_hospital, suggest_slug

from .forms import DemoRequestForm, OnboardingForm, SignupForm, SlugCheckForm
from .models import SignupRequest, SignupStatus

logger = logging.getLogger(__name__)


def _client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return (forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR")) or None


class PublicPageMixin:
    """Shared context for every marketing page.

    It forces the platform's own branding, overriding the context processor. Without
    this, a visitor who happens to be signed in to a hospital saw the vendor's homepage
    and pricing wearing that hospital's name, logo and colours -- which both looks
    broken and tells anyone at a shared workstation which hospital the last person
    works for. A view's context beats a context processor, so setting them here wins.
    """

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        platform = resolve_branding(tenant=None)
        context.update(
            {
                "is_public_site": True,
                "modules": MODULES,
                "brand": platform.site,
                "theme": platform.theme,
                "theme_mode": platform.mode,
                "theme_label": platform.active_label,
                "theme_rtl": False,
            }
        )
        return context


class HomeView(PublicPageMixin, TemplateView):
    template_name = "public/home.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["plans"] = Plan.objects.filter(is_active=True, is_public=True)[:3]
        identity = PlatformIdentity.current()
        context["tour"] = identity if identity and identity.demo_video else None
        return context


class FeaturesView(PublicPageMixin, TemplateView):
    template_name = "public/features.html"


class PricingView(PublicPageMixin, TemplateView):
    """Prices come from `Plan`, never from the template.

    A price typed into HTML is a price that disagrees with the invoice sooner or later.
    """

    template_name = "public/pricing.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        plans = list(Plan.objects.filter(is_active=True, is_public=True))
        context["plans"] = plans
        # Cells are pre-aligned to `plans` order: a template cannot index a dict by a
        # plan's id, and a comparison table that silently shows blanks is worse than none.
        context["module_rows"] = [
            {"key": key, "label": label, "cells": [plan.has_module(key) for plan in plans]}
            for key, (label, _desc) in MODULES.items()
        ]
        return context


class ContactView(PublicPageMixin, CreateView):
    """A demo request. Succeeds loudly so nobody wonders whether it sent."""

    template_name = "public/contact.html"
    form_class = DemoRequestForm

    def get_success_url(self):
        return reverse("public:contact_thanks")

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, _("Thank you -- we will be in touch."))
        return response


class ContactThanksView(PublicPageMixin, TemplateView):
    template_name = "public/contact_thanks.html"


# ================================================================================ signup
class SignupView(PublicPageMixin, FormView):
    """Step one. Records the request; creates nothing yet.

    The hospital is only built once the address is verified -- see
    `apps.public.models.SignupRequest` for why.
    """

    template_name = "public/signup.html"
    form_class = SignupForm

    def get_initial(self):
        initial = super().get_initial()
        plan_slug = self.request.GET.get("plan")
        if plan_slug:
            initial["plan"] = Plan.objects.filter(slug=plan_slug, is_active=True).first()
        return initial

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["plans"] = Plan.objects.filter(is_active=True, is_public=True)
        business = self.business_plan()
        context["is_shop"] = business is not None and business.is_shop
        context["business_plan"] = business
        return context

    def business_plan(self):
        """The plan being signed up for, when it looks after no patients (a medicine shop,
        a store, payroll or the books alone): the page then asks for a business, not a
        hospital."""
        chosen = self.request.POST.get("plan") or ""
        plan = Plan.objects.filter(pk=chosen).first() if chosen.isdigit() else self.get_initial().get("plan")
        return plan if plan is not None and not plan.sees_patients else None

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        plan = self.business_plan()
        if plan is not None and plan.is_shop:
            form.fields["hospital_name"].label = _("Shop name")
            form.fields["hospital_name"].widget.attrs["placeholder"] = _("Green Life Pharmacy")
            form.fields["slug"].widget.attrs["placeholder"] = _("green-life")
        elif plan is not None:
            form.fields["hospital_name"].label = _("Business name")
            form.fields["hospital_name"].widget.attrs["placeholder"] = _("Rahman Traders")
            form.fields["slug"].widget.attrs["placeholder"] = _("rahman-traders")
        return form

    def form_valid(self, form):
        signup = form.save(commit=False)
        signup.ip_address = _client_ip(self.request)
        signup.save()
        self._send_verification(signup)
        return redirect("public:signup_check_email")

    def _send_verification(self, signup):
        link = self.request.build_absolute_uri(reverse("public:signup_verify", args=[signup.token]))
        subject = _("Confirm your email to finish setting up %(name)s") % {"name": signup.hospital_name}
        body = _(
            "Hello %(name)s,\n\n"
            "Open this link to finish setting up %(hospital)s:\n\n%(link)s\n\n"
            "If you did not ask for this, ignore this message -- nothing has been created.\n"
        ) % {"name": signup.admin_name, "hospital": signup.hospital_name, "link": link}
        try:
            send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [signup.admin_email], fail_silently=False)
        except Exception:
            # Email is often unconfigured in development. Losing the signup because the
            # SMTP host is wrong would be worse than logging the link.
            logger.warning("Could not send the verification email for %s", signup.admin_email, exc_info=True)
            logger.info("Verification link for %s: %s", signup.admin_email, link)


class SignupCheckEmailView(PublicPageMixin, TemplateView):
    template_name = "public/signup_check_email.html"


def signup_verify(request, token):
    """Marks the address verified and sends the person into the wizard."""
    signup = get_object_or_404(SignupRequest, token=token)
    if signup.status == SignupStatus.PROVISIONED:
        messages.info(request, _("That hospital is already set up. Sign in to carry on."))
        return redirect("accounts:login")
    if signup.status == SignupStatus.REJECTED:
        messages.error(request, _("That signup was not accepted. Please contact us."))
        return redirect("public:contact")
    if not signup.is_verified:
        signup.mark_verified()
    return redirect("public:signup_setup", token=token)


class SignupSetupView(PublicPageMixin, FormView):
    """Step two: the onboarding wizard, and the moment the hospital is created."""

    template_name = "public/signup_setup.html"
    form_class = OnboardingForm

    def dispatch(self, request, *args, **kwargs):
        self.signup = get_object_or_404(SignupRequest, token=kwargs["token"])
        if self.signup.status == SignupStatus.PROVISIONED:
            messages.info(request, _("This hospital is already set up."))
            return redirect("accounts:login")
        if not self.signup.is_verified:
            return redirect("public:signup_check_email")
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["signup"] = self.signup
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["signup"] = self.signup
        return context

    def form_valid(self, form):
        data = form.cleaned_data
        plan = self.signup.plan or Plan.default_for_signup()
        try:
            tenant, admin = provision_hospital(
                name=self.signup.hospital_name,
                slug=self.signup.slug,
                admin_email=self.signup.admin_email,
                admin_name=self.signup.admin_name,
                admin_password=data["password1"],
                palette=data["palette"],
                plan=plan,
                # Asked for explicitly so that a signup starts a trial even on an
                # install with no plan catalogue seeded yet.
                trial_days=None if plan else settings.SIGNUP_TRIAL_DAYS,
                phone=data.get("phone", "") or self.signup.phone,
                address=data.get("address", ""),
            )
        except LicenceLimit as exc:
            form.add_error(None, str(exc))
            return self.form_invalid(form)
        except (SlugUnavailable, ValueError) as exc:
            # Somebody took the address between signing up and finishing. Offer a free one
            # rather than dead-ending them.
            form.add_error(
                None,
                _("%(problem)s Try '%(suggestion)s' -- go back and change the address.")
                % {"problem": exc, "suggestion": suggest_slug(self.signup.hospital_name)},
            )
            return self.form_invalid(form)

        self.signup.tenant = tenant
        self.signup.status = SignupStatus.PROVISIONED
        self.signup.save(update_fields=["tenant", "status", "updated_at"])

        # Sign them straight in: the promise is a usable hospital, not another login form.
        admin = get_user_model().objects.get(pk=admin.pk)
        login(self.request, admin, backend="django.contrib.auth.backends.ModelBackend")
        messages.success(self.request, _("Welcome to %s. Everything below is yours to change.") % tenant.name)
        return redirect("core:dashboard")


def slug_available(request):
    """Live check on the signup form. Returns JSON, never a hospital's details."""
    form = SlugCheckForm(request.GET)
    if not form.is_valid():
        return JsonResponse({"available": False, "message": _("Give an address.")})
    return JsonResponse(form.result())


def _platform_context():
    platform = resolve_branding(tenant=None)
    return {
        "is_public_site": True,
        "brand": platform.site,
        "theme": platform.theme,
        "theme_mode": platform.mode,
        "theme_rtl": False,
    }


def terms(request):
    return render(request, "public/terms.html", _platform_context())


def privacy(request):
    return render(request, "public/privacy.html", _platform_context())
