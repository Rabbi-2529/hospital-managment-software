from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth import views as auth_views
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DeleteView, FormView, TemplateView, UpdateView

from apps.core.choices import ThemeMode
from apps.core.datatables import DataTableColumn, ServerSideDataTableView
from apps.core.mixins import DashboardMixin, DashboardPermissionMixin
from apps.core.search import register_search
from apps.core.select2 import register_select2

from .forms import (
    EmailAuthenticationForm,
    PermissionMatrixForm,
    ProfileForm,
    RoleForm,
    StaffProfileForm,
    ThemePreferenceForm,
    UserForm,
    grouped_permissions,
)
from .models import LoginActivity, Role, StaffProfile

User = get_user_model()


# --------------------------------------------------------------------------- auth
class LoginView(auth_views.LoginView):
    template_name = "accounts/login.html"
    authentication_form = EmailAuthenticationForm
    redirect_authenticated_user = True


class LogoutView(auth_views.LogoutView):
    next_page = reverse_lazy("accounts:login")


class PasswordChangeView(DashboardMixin, auth_views.PasswordChangeView):
    template_name = "accounts/password_change.html"
    success_url = reverse_lazy("accounts:profile")
    page_title = _("Change password")
    active_menu = "profile"

    def form_valid(self, form):
        messages.success(self.request, _("Your password has been changed."))
        return super().form_valid(form)


class PasswordResetView(auth_views.PasswordResetView):
    template_name = "accounts/password_reset.html"
    email_template_name = "accounts/password_reset_email.txt"
    subject_template_name = "accounts/password_reset_subject.txt"
    success_url = reverse_lazy("accounts:password_reset_done")


class PasswordResetDoneView(auth_views.PasswordResetDoneView):
    template_name = "accounts/password_reset_done.html"


class PasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    template_name = "accounts/password_reset_confirm.html"
    success_url = reverse_lazy("accounts:password_reset_complete")


class PasswordResetCompleteView(auth_views.PasswordResetCompleteView):
    template_name = "accounts/password_reset_complete.html"


# --------------------------------------------------------------------------- staff
def _user_actions(obj, view):
    return format_html(
        '<a class="btn btn-sm btn-ghost" href="{}">Edit</a>', reverse("accounts:user_edit", args=[obj.pk])
    )


def _user_roles(obj, view):
    names = [role.name for role in obj.roles.all()]
    if not names:
        return format_html('<span class="text-muted">{}</span>', _("No role"))
    return format_html_join(" ", '<span class="chip">{}</span>', ((n,) for n in names))


def _user_status(obj, view):
    css = "ok" if obj.is_active else "off"
    label = _("Active") if obj.is_active else _("Disabled")
    return format_html('<span class="status status-{}">{}</span>', css, label)


class UserTableView(ServerSideDataTableView):
    model = User
    permission_required = "accounts.view_user"
    export_filename = "staff"
    default_order = ("full_name",)
    columns = [
        DataTableColumn("full_name", title=_("Name")),
        DataTableColumn("email", title=_("Email")),
        DataTableColumn("phone", title=_("Phone")),
        DataTableColumn("roles", orderable=False, searchable=False, render=_user_roles, title=_("Roles")),
        DataTableColumn("is_active", render=_user_status, searchable=False, title=_("Status")),
        DataTableColumn("actions", orderable=False, searchable=False, render=_user_actions, title=_("")),
    ]

    def get_base_queryset(self):
        # Platform staff never belong to a hospital, so they cannot appear here.
        return User.objects.filter(tenant=self.request.tenant).prefetch_related("roles")


class UserListView(DashboardPermissionMixin, TemplateView):
    template_name = "accounts/user_list.html"
    permission_required = "accounts.view_user"
    page_title = _("Staff & users")
    page_subtitle = _("Everyone who can sign in to this hospital.")
    active_menu = "users"
    breadcrumbs = [{"label": _("Administration")}, {"label": _("Staff & users")}]


class UserCreateView(DashboardPermissionMixin, CreateView):
    model = User
    form_class = UserForm
    template_name = "accounts/user_form.html"
    permission_required = "accounts.add_user"
    success_url = reverse_lazy("accounts:user_list")
    page_title = _("Add staff member")
    active_menu = "users"

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tenant": self.request.tenant}

    def form_valid(self, form):
        response = super().form_valid(form)
        StaffProfile.objects.get_or_create(user=self.object, defaults={"tenant": self.request.tenant})
        messages.success(self.request, _("%(name)s can now sign in.") % {"name": self.object.full_name})
        return response


class UserUpdateView(DashboardPermissionMixin, UpdateView):
    model = User
    form_class = UserForm
    template_name = "accounts/user_form.html"
    permission_required = "accounts.change_user"
    success_url = reverse_lazy("accounts:user_list")
    page_title = _("Edit staff member")
    active_menu = "users"

    def get_queryset(self):
        return User.objects.filter(tenant=self.request.tenant)

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tenant": self.request.tenant}

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        profile, _created = StaffProfile.objects.get_or_create(
            user=self.object, defaults={"tenant": self.request.tenant}
        )
        context["profile_form"] = StaffProfileForm(
            self.request.POST or None, self.request.FILES or None, instance=profile
        )
        return context

    def form_valid(self, form):
        response = super().form_valid(form)
        profile_form = self.get_context_data()["profile_form"]
        if profile_form.is_valid():
            profile_form.save()
        messages.success(self.request, _("Changes saved."))
        return response


# --------------------------------------------------------------------------- roles
def _role_actions(obj, view):
    edit = format_html(
        '<a class="btn btn-sm btn-ghost" href="{}">Edit</a>', reverse("accounts:role_edit", args=[obj.pk])
    )
    if obj.is_system:
        return edit
    return format_html(
        '{} <a class="btn btn-sm btn-ghost danger" href="{}">Delete</a>',
        edit,
        reverse("accounts:role_delete", args=[obj.pk]),
    )


class RoleTableView(ServerSideDataTableView):
    model = Role
    permission_required = "accounts.view_role"
    export_filename = "roles"
    default_order = ("name",)
    columns = [
        DataTableColumn("name", title=_("Role")),
        DataTableColumn("description", title=_("Description")),
        DataTableColumn("user_count", searchable=False, title=_("Staff")),
        DataTableColumn("permission_count", searchable=False, title=_("Permissions")),
        DataTableColumn("actions", orderable=False, searchable=False, render=_role_actions, title=_("")),
    ]

    def get_base_queryset(self):
        return Role.objects.annotate(user_count=Count("users", distinct=True)).annotate(
            permission_count=Count("permissions", distinct=True)
        )


class RoleListView(DashboardPermissionMixin, TemplateView):
    template_name = "accounts/role_list.html"
    permission_required = "accounts.view_role"
    page_title = _("Roles & permissions")
    page_subtitle = _("What each kind of staff member may do.")
    active_menu = "roles"
    breadcrumbs = [{"label": _("Administration")}, {"label": _("Roles")}]


class RoleCreateView(DashboardPermissionMixin, CreateView):
    model = Role
    form_class = RoleForm
    template_name = "accounts/role_form.html"
    permission_required = "accounts.add_role"
    success_url = reverse_lazy("accounts:role_list")
    page_title = _("Add role")
    active_menu = "roles"

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tenant": self.request.tenant}


class RoleUpdateView(DashboardPermissionMixin, UpdateView):
    model = Role
    form_class = RoleForm
    template_name = "accounts/role_form.html"
    permission_required = "accounts.change_role"
    success_url = reverse_lazy("accounts:role_list")
    page_title = _("Edit role")
    active_menu = "roles"

    def get_queryset(self):
        return Role.objects.all()

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tenant": self.request.tenant}


class RoleDeleteView(DashboardPermissionMixin, DeleteView):
    model = Role
    template_name = "accounts/role_confirm_delete.html"
    permission_required = "accounts.delete_role"
    success_url = reverse_lazy("accounts:role_list")
    page_title = _("Delete role")
    active_menu = "roles"

    def get_queryset(self):
        # System roles are seeded with the hospital and must stay.
        return Role.objects.filter(is_system=False)


class PermissionMatrixView(DashboardPermissionMixin, FormView):
    """Roles down the side, permissions across the top, checkboxes in between."""

    template_name = "accounts/permission_matrix.html"
    form_class = PermissionMatrixForm
    permission_required = "accounts.change_role"
    success_url = reverse_lazy("accounts:permission_matrix")
    page_title = _("Permission matrix")
    page_subtitle = _("Tick what each role may do. Changes apply immediately.")
    active_menu = "roles"
    breadcrumbs = [{"label": _("Administration")}, {"label": _("Permission matrix")}]

    def _roles(self):
        return list(Role.objects.prefetch_related("permissions"))

    def _groups(self):
        return grouped_permissions()

    def _permissions(self):
        return [permission for group in self._groups().values() for permission in group]

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "roles": self._roles(), "permissions": self._permissions()}

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        roles = self._roles()
        groups = self._groups()
        held = {role.pk: {p.pk for p in role.permissions.all()} for role in roles}
        context["roles"] = roles
        context["groups"] = [
            {
                "label": label.replace("_", " ").title(),
                "permissions": [
                    {
                        "permission": permission,
                        "cells": [
                            {
                                "name": f"perm_{role.pk}_{permission.pk}",
                                "checked": permission.pk in held[role.pk],
                                "role": role,
                            }
                            for role in roles
                        ],
                    }
                    for permission in permissions
                ],
            }
            for label, permissions in groups.items()
        ]
        return context

    def form_valid(self, form):
        changed = form.apply()
        messages.success(
            self.request,
            (
                _("Permissions updated for %(count)d role(s).") % {"count": changed}
                if changed
                else _("No changes.")
            ),
        )
        return super().form_valid(form)


# --------------------------------------------------------------------------- activity
class LoginActivityTableView(ServerSideDataTableView):
    permission_required = "accounts.view_user"
    export_filename = "login-activity"
    default_order = ("-created_at",)
    columns = [
        DataTableColumn(
            "created_at",
            title=_("When"),
            render=lambda o, v: timezone.localtime(o.created_at).strftime("%Y-%m-%d %H:%M"),
        ),
        DataTableColumn("email_attempted", title=_("Email")),
        DataTableColumn("result", title=_("Result")),
        DataTableColumn("ip_address", title=_("IP")),
        DataTableColumn("user_agent", title=_("Browser")),
    ]

    def get_base_queryset(self):
        # LoginActivity is not tenant-owned, so the scoping is explicit here.
        return LoginActivity.for_tenant(self.request.tenant)


class LoginActivityListView(DashboardPermissionMixin, TemplateView):
    template_name = "accounts/login_activity.html"
    permission_required = "accounts.view_user"
    page_title = _("Login activity")
    page_subtitle = _("Every sign-in to this hospital, successful or not.")
    active_menu = "login_activity"
    breadcrumbs = [{"label": _("Administration")}, {"label": _("Login activity")}]


# --------------------------------------------------------------------------- self-service
class ProfileView(DashboardMixin, UpdateView):
    template_name = "accounts/profile.html"
    form_class = ProfileForm
    success_url = reverse_lazy("accounts:profile")
    page_title = _("My profile")
    active_menu = "profile"

    def get_object(self, queryset=None):
        return self.request.user

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["theme_form"] = ThemePreferenceForm(instance=self.request.user)
        context["recent_logins"] = LoginActivity.objects.filter(user=self.request.user)[:10]
        return context

    def form_valid(self, form):
        messages.success(self.request, _("Profile updated."))
        return super().form_valid(form)


class ThemePreferenceView(DashboardMixin, UpdateView):
    """Saves a staff member's own palette and light/dark choice."""

    form_class = ThemePreferenceForm
    template_name = "accounts/profile.html"
    success_url = reverse_lazy("accounts:profile")

    def get_object(self, queryset=None):
        return self.request.user

    def form_valid(self, form):
        messages.success(self.request, _("Appearance preference saved."))
        return super().form_valid(form)


@require_POST
def toggle_theme_mode(request):
    """The topbar light/dark switch."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "not authenticated"}, status=403)
    mode = request.POST.get("mode", "")
    valid = {choice for choice, _label in ThemeMode.choices}
    request.user.theme_mode = mode if mode in valid else ""
    request.user.save(
        update_fields=["theme_mode", "updated_at"] if hasattr(request.user, "updated_at") else ["theme_mode"]
    )
    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({"mode": request.user.theme_mode})
    return redirect(request.META.get("HTTP_REFERER", "/"))


@require_POST
def choose_language(request):
    """The English / বাংলা switch in the top bar and on the login page.

    Signed in, it is kept on the person, so it follows them to another computer;
    signed out, in Django's language cookie. Either way the page they were on comes back.
    """
    from django.conf import settings
    from django.utils.http import url_has_allowed_host_and_scheme

    language = request.POST.get("language", "")
    if language not in {code for code, _name in settings.LANGUAGES}:
        language = settings.LANGUAGE_CODE
    back = request.POST.get("next") or request.META.get("HTTP_REFERER") or "/"
    if not url_has_allowed_host_and_scheme(back, {request.get_host()}, require_https=request.is_secure()):
        back = "/"
    response = redirect(back)
    if request.user.is_authenticated:
        request.user.language = language
        request.user.save(update_fields=["language"])
    response.set_cookie(
        settings.LANGUAGE_COOKIE_NAME,
        language,
        max_age=365 * 24 * 3600,
        samesite="Lax",
        secure=request.is_secure(),
    )
    return response


# --------------------------------------------------------------------------- select2
register_select2(
    "user",
    model=User,
    search_fields=["full_name", "email", "phone"],
    label=lambda u: u.full_name,
    subtitle=lambda u: u.email,
    permission="accounts.view_user",
    order_by=("full_name",),
)
register_select2(
    "role",
    model=Role,
    search_fields=["name", "description"],
    label=lambda r: r.name,
    permission="accounts.view_role",
    order_by=("name",),
)


# --------------------------------------------------------------------------- command palette
def _search_staff(term, request):
    for user in User.objects.filter(tenant=request.tenant).filter(
        Q(full_name__icontains=term) | Q(email__icontains=term) | Q(phone__icontains=term)
    )[:5]:
        yield {
            "title": user.full_name,
            "subtitle": user.email,
            "url": reverse("accounts:user_edit", args=[user.pk]),
        }


register_search("staff", label=_("Staff"), search=_search_staff, icon="user", permission="accounts.view_user")
