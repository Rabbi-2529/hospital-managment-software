"""Phase 2 -- accounts, roles and permissions."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse

import pytest

from apps.accounts.models import LoginActivity, Role, StaffProfile
from apps.accounts.services import ensure_default_roles
from apps.core.tenancy import tenant_context

User = get_user_model()
pytestmark = pytest.mark.django_db


class TestSigningIn:
    def test_staff_sign_in_with_their_email(self, client, user_a):
        response = client.post(
            reverse("accounts:login"), {"username": "admin@alpha.test", "password": "alpha-pass-123"}
        )
        assert response.status_code == 302
        assert client.session.get("_auth_user_id") == str(user_a.pk)

    def test_a_wrong_password_is_refused(self, client, user_a):
        response = client.post(
            reverse("accounts:login"), {"username": "admin@alpha.test", "password": "wrong"}
        )
        assert response.status_code == 200
        assert "_auth_user_id" not in client.session

    def test_successful_sign_in_is_recorded_against_the_hospital(self, client, user_a, tenant_a):
        client.post(reverse("accounts:login"), {"username": user_a.email, "password": "alpha-pass-123"})
        entry = LoginActivity.objects.latest("created_at")
        assert entry.result == LoginActivity.Result.SUCCESS
        assert entry.tenant_id == tenant_a.pk
        assert entry.user_id == user_a.pk

    def test_a_failed_attempt_is_recorded_too(self, client, user_a):
        client.post(reverse("accounts:login"), {"username": user_a.email, "password": "nope"})
        entry = LoginActivity.objects.latest("created_at")
        assert entry.result == LoginActivity.Result.FAILED
        assert entry.email_attempted == user_a.email

    def test_an_attempt_on_an_unknown_address_is_still_recorded(self, client, db):
        client.post(reverse("accounts:login"), {"username": "nobody@nowhere.test", "password": "x"})
        entry = LoginActivity.objects.latest("created_at")
        assert entry.user_id is None
        assert entry.tenant_id is None
        assert entry.email_attempted == "nobody@nowhere.test"

    def test_activity_is_filtered_to_one_hospital(self, client, user_a, user_b, tenant_a):
        client.post(reverse("accounts:login"), {"username": user_a.email, "password": "alpha-pass-123"})
        client.logout()  # LoginView redirects an already-signed-in visitor without authenticating
        client.post(reverse("accounts:login"), {"username": user_b.email, "password": "beta-pass-123"})

        assert LoginActivity.objects.count() == 2
        assert LoginActivity.for_tenant(tenant_a).count() == 1


class TestRolesAndPermissions:
    def test_a_user_with_no_role_has_no_permissions(self, user_a):
        assert not user_a.has_perm("accounts.view_user")

    def test_a_role_grants_its_permissions(self, user_a, grant):
        grant(user_a, "accounts.view_user")
        assert user_a.has_perm("accounts.view_user")
        assert not user_a.has_perm("accounts.delete_user")

    def test_hospital_admin_reaches_everything_in_our_apps(self, admin_a):
        assert admin_a.has_perm("accounts.view_user")
        assert admin_a.has_perm("branding.change_themesetting")
        assert admin_a.has_perm("accounts.delete_role")

    def test_the_same_role_name_may_exist_in_two_hospitals(self, two_tenants):
        tenant_a, tenant_b = two_tenants
        with tenant_context(tenant_a):
            Role.objects.create(tenant=tenant_a, name="Duty Doctor")
        with tenant_context(tenant_b):
            Role.objects.create(tenant=tenant_b, name="Duty Doctor")
        assert Role.all_objects.filter(name="Duty Doctor").count() == 2

    def test_a_role_name_is_unique_inside_one_hospital(self, tenant_a):
        from django.db.utils import IntegrityError

        with tenant_context(tenant_a):
            Role.objects.create(tenant=tenant_a, name="Duty Doctor")
            with pytest.raises(IntegrityError):
                Role.objects.create(tenant=tenant_a, name="Duty Doctor")

    def test_seeding_is_safe_to_run_twice(self, tenant_a):
        first = ensure_default_roles(tenant_a)
        second = ensure_default_roles(tenant_a)
        assert len(first) > 0
        assert second == []
        with tenant_context(tenant_a):
            assert Role.objects.count() == len(first)

    def test_the_staff_form_never_offers_another_hospitals_roles(self, two_tenants):
        """The only way to attach a role is this form, so this is where it is stopped."""
        from apps.accounts.forms import UserForm

        tenant_a, tenant_b = two_tenants
        with tenant_context(tenant_b):
            foreign = Role.objects.create(tenant=tenant_b, name="Theirs")
        with tenant_context(tenant_a):
            own = Role.objects.create(tenant=tenant_a, name="Ours")
            offered = list(UserForm(tenant=tenant_a).fields["roles"].queryset)

        assert own in offered
        assert foreign not in offered

    def test_role_lookups_are_scoped_to_the_hospital(self, two_tenants):
        tenant_a, tenant_b = two_tenants
        with tenant_context(tenant_b):
            foreign = Role.objects.create(tenant=tenant_b, name="Theirs")
        with tenant_context(tenant_a):
            assert Role.objects.filter(pk=foreign.pk).first() is None


class TestPermissionMatrix:
    def test_the_matrix_lists_every_role(self, client, admin_a):
        client.force_login(admin_a)
        response = client.get(reverse("accounts:permission_matrix"))
        assert response.status_code == 200
        assert b"Hospital Admin" in response.content
        assert b"Receptionist" in response.content

    def test_ticking_a_box_grants_the_permission(self, client, admin_a, tenant_a):
        client.force_login(admin_a)
        with tenant_context(tenant_a):
            role = Role.objects.get(name="Receptionist")
        permission = Permission.objects.get(content_type__app_label="accounts", codename="view_user")

        response = client.post(
            reverse("accounts:permission_matrix"), {f"perm_{role.pk}_{permission.pk}": "on"}
        )
        assert response.status_code == 302
        assert permission in role.permissions.all()

    def test_unticking_removes_it_again(self, client, admin_a, tenant_a):
        client.force_login(admin_a)
        with tenant_context(tenant_a):
            role = Role.objects.get(name="Receptionist")
        permission = Permission.objects.get(content_type__app_label="accounts", codename="view_user")
        role.permissions.add(permission)

        client.post(reverse("accounts:permission_matrix"), {})
        assert permission not in role.permissions.all()

    def test_it_needs_permission_of_its_own(self, client, user_a):
        client.force_login(user_a)
        assert client.get(reverse("accounts:permission_matrix")).status_code == 403


class TestStaffScreens:
    def test_the_staff_list_needs_permission(self, client, user_a):
        client.force_login(user_a)
        assert client.get(reverse("accounts:user_list")).status_code == 403

    def test_an_administrator_can_add_a_staff_member(self, client, admin_a, tenant_a):
        client.force_login(admin_a)
        response = client.post(
            reverse("accounts:user_add"),
            {
                "email": "nurse@alpha.test",
                "full_name": "Nasrin Akter",
                "phone": "01700000000",
                "is_active": "on",
                "password1": "ward-pass-2026",
                "password2": "ward-pass-2026",
            },
        )
        assert response.status_code == 302
        created = User.objects.get(email="nurse@alpha.test")
        assert created.tenant_id == tenant_a.pk
        assert created.check_password("ward-pass-2026")
        # StaffProfile is tenant-owned, so reading it needs an active hospital -- outside
        # a request there is none, and the manager correctly returns nothing.
        assert not StaffProfile.objects.filter(user=created).exists()
        with tenant_context(tenant_a):
            assert StaffProfile.objects.filter(user=created).exists()

    def test_mismatched_passwords_are_refused(self, client, admin_a):
        client.force_login(admin_a)
        response = client.post(
            reverse("accounts:user_add"),
            {
                "email": "x@alpha.test",
                "full_name": "X",
                "is_active": "on",
                "password1": "ward-pass-2026",
                "password2": "different-pass",
            },
        )
        assert response.status_code == 200
        assert not User.objects.filter(email="x@alpha.test").exists()

    def test_another_hospitals_staff_cannot_be_opened(self, client, admin_a, user_b):
        client.force_login(admin_a)
        assert client.get(reverse("accounts:user_edit", args=[user_b.pk])).status_code == 404

    def test_platform_staff_are_kept_out_of_hospital_screens(self, client, platform_user):
        client.force_login(platform_user)
        assert client.get(reverse("core:dashboard")).status_code == 403

    def test_the_dashboard_needs_a_sign_in(self, client):
        response = client.get(reverse("core:dashboard"))
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]

    def test_the_dashboard_renders_for_staff(self, client, admin_a):
        client.force_login(admin_a)
        response = client.get(reverse("core:dashboard"))
        assert response.status_code == 200
        assert b"Dashboard" in response.content


class TestSelfService:
    def test_a_staff_member_can_change_their_own_details(self, client, user_a):
        client.force_login(user_a)
        response = client.post(
            reverse("accounts:profile"), {"full_name": "Alpha Administrator", "phone": "0171"}
        )
        assert response.status_code == 302
        user_a.refresh_from_db()
        assert user_a.full_name == "Alpha Administrator"

    def test_the_light_dark_switch_is_remembered(self, client, user_a):
        client.force_login(user_a)
        response = client.post(reverse("accounts:toggle_theme_mode"), {"mode": "dark"})
        assert response.status_code in (200, 302)
        user_a.refresh_from_db()
        assert user_a.theme_mode == "dark"

    def test_a_nonsense_mode_is_ignored(self, client, user_a):
        client.force_login(user_a)
        client.post(reverse("accounts:toggle_theme_mode"), {"mode": "neon"})
        user_a.refresh_from_db()
        assert user_a.theme_mode == ""

    def test_changing_a_password_works_end_to_end(self, client, user_a):
        client.force_login(user_a)
        response = client.post(
            reverse("accounts:password_change"),
            {
                "old_password": "alpha-pass-123",
                "new_password1": "brand-new-pass-99",
                "new_password2": "brand-new-pass-99",
            },
        )
        assert response.status_code == 302
        user_a.refresh_from_db()
        assert user_a.check_password("brand-new-pass-99")


class TestNavigation:
    def test_the_menu_only_shows_what_the_user_may_open(self, user_a, grant):
        from apps.core.navigation import build_menu

        # The dashboard, the Help & guide and Get the app are for everyone; nothing else without a permission.
        assert all(
            section.get("key") in {"dashboard", "guide", "get_app"} for section in build_menu(user_a)
        ), "a member of staff with no permissions should see nothing but the dashboard, guide and apps"
        grant(user_a, "accounts.view_user")
        labels = [child["key"] for section in build_menu(user_a) for child in section.get("children", [])]
        assert "users" in labels
        assert "branding" not in labels

    def test_an_administrator_sees_the_settings_section(self, admin_a):
        from apps.core.navigation import build_menu

        labels = [child["key"] for section in build_menu(admin_a) for child in section.get("children", [])]
        assert {"users", "roles", "branding", "appearance", "presets"} <= set(labels)


class TestAccessRedirects:
    """A deep link should send a signed-out visitor to sign in, not slam a 403 on them."""

    @pytest.mark.parametrize(
        "name",
        [
            "core:dashboard",
            "accounts:user_list",
            "accounts:role_list",
            "branding:identity",
            "branding:appearance",
        ],
    )
    def test_anonymous_visitors_are_sent_to_sign_in(self, client, db, name):
        response = client.get(reverse(name))
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]

    @pytest.mark.parametrize("name", ["accounts:user_list", "branding:appearance"])
    def test_signed_in_staff_without_permission_get_403(self, client, user_a, name):
        client.force_login(user_a)
        assert client.get(reverse(name)).status_code == 403


@pytest.mark.django_db
class TestRolePermissionsStayCurrent:
    """A hospital provisioned before a phase shipped must not be stuck behind it.

    This class exists because of a real one: the day Phase 7 landed, a hospital
    administrator who had signed up a week earlier got a 403 on the patient list.
    Roles are seeded at provisioning, so nothing had ever granted the new app's
    permissions to hospitals that already existed.
    """

    def _admin_role(self, tenant):
        from apps.accounts.models import Role

        with tenant_context(tenant):
            return Role.objects.get(tenant=tenant, name="Hospital Admin")

    def test_a_hospital_admin_can_reach_every_app_we_ship(self, tenant_a, admin_a):
        from django.conf import settings

        for app in settings.LOCAL_APPS:
            label = app.rsplit(".", 1)[-1]
            if label in {"core", "platform", "public"}:
                continue  # no models of their own that a hospital administers
            perms = {p.split(".")[0] for p in admin_a.get_all_permissions()}
            assert label in perms or not _app_has_models(
                label
            ), f"a hospital admin cannot reach anything in {label}"

    def test_a_role_left_behind_by_a_new_phase_is_caught_up(self, tenant_a, admin_a):
        from django.contrib.auth.models import Permission

        from apps.accounts.services import sync_role_permissions

        role = self._admin_role(tenant_a)
        dropped = Permission.objects.get(content_type__app_label="patients", codename="view_patient")
        role.permissions.remove(dropped)
        # Permissions are cached on the user object, so re-fetch rather than re-read.
        fresh = get_user_model().objects.get(pk=admin_a.pk)
        assert not fresh.has_perm("patients.view_patient")

        changed = sync_role_permissions(tenant_a)

        assert changed, "the sync reported no change after a permission went missing"
        assert role.permissions.filter(pk=dropped.pk).exists()

    def test_the_sync_leaves_a_tuned_role_alone(self, tenant_a, admin_a):
        """A role a hospital has shaped for itself is theirs, not ours to rewrite."""
        from django.contrib.auth.models import Permission

        from apps.accounts.models import Role
        from apps.accounts.services import sync_role_permissions

        with tenant_context(tenant_a):
            nurse = Role.objects.get(tenant=tenant_a, name="Nurse")
            extra = Permission.objects.get(content_type__app_label="patients", codename="delete_patient")
            nurse.permissions.add(extra)

        sync_role_permissions(tenant_a)

        with tenant_context(tenant_a):
            nurse.refresh_from_db()
            assert nurse.permissions.filter(
                pk=extra.pk
            ).exists(), "the sync overwrote a permission a hospital had granted itself"

    def test_the_command_reports_what_it_changed(self, tenant_a, admin_a, capsys):
        from django.contrib.auth.models import Permission
        from django.core.management import call_command

        role = self._admin_role(tenant_a)
        role.permissions.remove(
            Permission.objects.get(content_type__app_label="patients", codename="view_patient")
        )
        call_command("sync_roles", slug=tenant_a.slug)
        out = capsys.readouterr().out
        assert "Hospital Admin" in out and "1 permission" in out

    def test_a_receptionist_can_register_but_not_record_clinical_facts(self, tenant_a, user_a):
        from apps.accounts.models import Role
        from apps.accounts.services import ensure_default_roles

        ensure_default_roles(tenant_a)
        with tenant_context(tenant_a):
            user_a.roles.add(Role.objects.get(tenant=tenant_a, name="Receptionist"))
        user_a.refresh_from_db()
        assert user_a.has_perm("patients.add_patient")
        assert user_a.has_perm("patients.change_patient")
        assert not user_a.has_perm(
            "patients.add_patientallergy"
        ), "a receptionist should not be recording allergies"
        assert not user_a.has_perm("patients.delete_patient")

    def test_a_doctor_can_record_clinical_facts(self, tenant_a, user_a):
        from apps.accounts.models import Role
        from apps.accounts.services import ensure_default_roles

        ensure_default_roles(tenant_a)
        with tenant_context(tenant_a):
            user_a.roles.add(Role.objects.get(tenant=tenant_a, name="Doctor"))
        user_a.refresh_from_db()
        assert user_a.has_perm("patients.add_patientallergy")
        assert user_a.has_perm("patients.view_patient")
        assert user_a.has_perm("masters.view_diagnosis")

    def test_hr_prepares_the_payroll_and_somebody_else_approves_it(self, tenant_a):
        from apps.accounts.models import Role
        from apps.accounts.services import ensure_default_roles

        ensure_default_roles(tenant_a)
        with tenant_context(tenant_a):
            hr = Role.objects.get(tenant=tenant_a, name="HR")
            held = set(hr.permissions.values_list("codename", flat=True))
            assert {"add_payrollrun", "approve_leaveapplication"} <= held
            assert not held & {"approve_payrollrun", "pay_payrollrun", "approve_loan", "view_patient"}


def _app_has_models(label):
    from django.apps import apps as django_apps

    try:
        return bool(django_apps.get_app_config(label).get_models())
    except LookupError:
        return False


@pytest.mark.django_db
def test_standard_roles_gain_new_modules_without_losing_their_tuning(tenant_a):
    """A hospital older than the EMR had doctors who could not open a consultation."""
    from django.core.management import call_command

    from apps.accounts.services import ensure_default_roles
    from apps.core.tenancy import tenant_context

    ensure_default_roles(tenant_a)
    with tenant_context(tenant_a):
        doctor = Role.objects.get(tenant=tenant_a, name="Doctor")
        doctor.permissions.remove(*doctor.permissions.filter(content_type__app_label="emr"))
        doctor.permissions.remove(doctor.permissions.get(codename="change_patient"))

    def holds(codename):
        with tenant_context(tenant_a):
            return doctor.permissions.filter(codename=codename).exists()

    call_command("sync_roles", slug=tenant_a.slug)
    assert not holds("add_consultation"), "tuned roles are left alone unless asked"
    call_command("sync_roles", slug=tenant_a.slug, standard_roles=True)
    assert holds("add_consultation")
    assert not holds("change_patient"), "access the hospital narrowed stays narrowed"


@pytest.mark.django_db
def test_entering_and_releasing_a_result_are_different_peoples_permissions(tenant_a):
    from apps.accounts.services import ensure_default_roles
    from apps.core.tenancy import tenant_context

    ensure_default_roles(tenant_a)
    with tenant_context(tenant_a):

        def codes(name):
            return set(
                Role.objects.get(tenant=tenant_a, name=name).permissions.values_list("codename", flat=True)
            )

        signing = {"verify_laborder", "release_laborder"}
        assert signing <= codes("Pathologist")
        assert not signing & codes("Lab Technician")
        assert not signing & codes("Doctor")
        assert "change_labresult" in codes("Lab Technician")


@pytest.mark.django_db
def test_the_dashboard_counts_real_sign_ins_and_only_for_those_who_manage_staff(
    client, tenant_a, admin_a, user_a, grant
):
    """It drew seven invented bars, and showed every role who had signed in and when."""
    from datetime import timedelta

    from django.contrib.auth import get_user_model
    from django.utils import timezone

    from apps.accounts.models import LoginActivity

    old = LoginActivity.objects.create(
        tenant=tenant_a, user=admin_a, email_attempted="a", result=LoginActivity.Result.SUCCESS
    )
    LoginActivity.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=9))
    client.force_login(admin_a)
    context = client.get(reverse("core:dashboard")).context
    assert context["sign_in_chart"]["values"] == [0, 0, 0, 0, 0, 0, 1]

    nurse = get_user_model().objects.create_user(
        email="n@alpha.test", password="x-pass-12345", full_name="Nurse", tenant=tenant_a
    )
    client.force_login(grant(nurse, "patients.view_patient"))
    response = client.get(reverse("core:dashboard"))
    assert b"Recent sign-ins" not in response.content
    assert reverse("patients:list").encode() in response.content
