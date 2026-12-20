"""Licence keys: signed by the vendor, checked offline, one per installation.

What must hold: a key nobody signed (or a changed one) is refused; a copy without a key in
force records nothing new but still reads and prints every record; a key's modules and
limits bind every hospital on the copy.
"""

from datetime import date, timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone

import pytest

from apps.core.tenancy import tenant_context
from apps.licensing import keys
from apps.licensing import state as licensing
from apps.licensing.models import InstalledLicence
from apps.tenants.services import provision_hospital

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


@pytest.fixture
def vendor(tmp_path, monkeypatch):
    """A signing key of the tests' own, and a vendor.pub holding only its public half."""
    private = keys.new_private()
    pub = tmp_path / "vendor.pub"
    pub.write_text(keys.public_line(private) + "  # tests\n", encoding="utf-8")
    monkeypatch.setattr(keys, "VENDOR_KEYS", pub)
    return private


@pytest.fixture(autouse=True)
def fresh_status():
    """Each test reads the licence anew, not what the last one left in memory."""
    licensing.forget()
    yield
    licensing.forget()


@pytest.fixture
def enforced(settings, vendor):
    settings.LICENCE_REQUIRED = True
    settings.LICENCE_KEY = ""
    return vendor


def issue(private, *, days=365, modules=None, **limits):
    return keys.sign(
        private,
        id="t1",
        licensee="City Hospital",
        issued=TODAY,
        expires=TODAY + timedelta(days=days),
        modules=modules,
        limits=limits,
    )


def install(private, **kwargs):
    InstalledLicence.objects.create(key=issue(private, **kwargs))
    licensing.forget()


# ------------------------------------------------------------------------- the key itself
def test_a_key_reads_back_as_issued(vendor):
    licence = keys.read(issue(vendor, modules=["opd", "lab"], hospitals=2, users=40))
    assert licence.licensee == "City Hospital"
    assert licence.modules == ("lab", "opd")
    assert (licence.limit("hospitals"), licence.limit("branches"), licence.limit("users")) == (2, 0, 40)
    assert licence.allows_module("lab") and not licence.allows_module("ipd")


def test_a_pasted_key_may_carry_spaces_and_line_breaks(vendor):
    key = issue(vendor)
    broken = "\n  ".join(key[i : i + 40] for i in range(0, len(key), 40))
    assert keys.read(broken).licensee == "City Hospital"


def test_a_changed_key_is_refused(vendor):
    prefix, body, signature = issue(vendor, users=5).split(".")
    payload = keys._unb64(body).replace(b'"users":5', b'"users":500')
    with pytest.raises(keys.BadKey):
        keys.read(f"{prefix}.{keys._b64(payload)}.{signature}")


def test_a_key_signed_by_anyone_else_is_refused(vendor):
    with pytest.raises(keys.BadKey):
        keys.read(issue(keys.new_private()))


@pytest.mark.parametrize("text", ["", "hello", "HMS1.abc", "HMS1.abc.def", "HMS2.a.b"])
def test_rubbish_is_not_a_key(vendor, text):
    with pytest.raises(keys.BadKey):
        keys.read(text)


def test_a_copy_with_no_vendor_key_trusts_nothing(vendor, tmp_path, monkeypatch):
    key = issue(vendor)
    monkeypatch.setattr(keys, "VENDOR_KEYS", tmp_path / "missing.pub")
    with pytest.raises(keys.BadKey):
        keys.read(key)


def test_the_copy_ships_a_vendor_key():
    assert keys.public_keys(), "apps/licensing/vendor.pub must hold the vendor's public key"


# ----------------------------------------------------------------------------- the dates
@pytest.mark.parametrize(
    "expires_in, state",
    [(200, "active"), (29, "ending"), (0, "ending"), (-1, "grace"), (-14, "grace"), (-15, "expired")],
)
def test_what_a_key_means_on_a_day(settings, vendor, expires_in, state):
    settings.LICENCE_GRACE_DAYS = 14
    status = licensing.evaluate(issue(vendor, days=expires_in))
    assert status.state == state
    assert status.working == (state != "expired")


def test_no_key_and_a_bad_key(vendor):
    assert licensing.evaluate("").state == "missing"
    assert licensing.evaluate("HMS1.x.y").state == "invalid"


def test_not_required_means_nothing_is_checked(settings, tenant_a):
    settings.LICENCE_REQUIRED = False
    assert licensing.status().state == "off"
    assert not tenant_a.is_read_only


def test_the_setting_wins_over_an_installed_key(enforced):
    install(enforced, days=-100)
    assert licensing.status().state == "expired"
    from django.conf import settings

    settings.LICENCE_KEY = issue(enforced)
    licensing.forget()
    status = licensing.status()
    assert (status.state, status.source) == ("active", "setting")


# --------------------------------------------------------------------- what it switches
def test_without_a_licence_records_are_read_only_but_open(client, enforced, admin_a):
    client.force_login(admin_a)
    assert admin_a.tenant.is_read_only
    page = client.get(reverse("core:dashboard"))
    assert page.status_code == 200
    assert "no licence in force" in page.content.decode()
    before = get_user_model().objects.count()
    response = client.post(
        reverse("accounts:user_add"), {"email": "new@alpha.test", "full_name": "New Person"}
    )
    assert response.status_code == 302
    assert get_user_model().objects.count() == before


def test_with_a_licence_the_hospital_works(client, enforced, admin_a):
    install(enforced)
    assert not admin_a.tenant.is_read_only
    client.force_login(admin_a)
    assert "no licence in force" not in client.get(reverse("core:dashboard")).content.decode()


def test_inside_the_grace_days_it_still_works_with_a_warning(client, enforced, admin_a):
    install(enforced, days=-3)
    assert not admin_a.tenant.is_read_only
    client.force_login(admin_a)
    assert "The licence has expired" in client.get(reverse("core:dashboard")).content.decode()


def test_a_module_outside_the_licence_is_gone_for_every_hospital(enforced, tenant_a, tenant_b):
    install(enforced, modules=["opd", "billing"])
    for tenant in (tenant_a, tenant_b):
        assert tenant.includes("opd")
        assert not tenant.includes("lab")
        assert not tenant.can("lab")


# ------------------------------------------------------------------------------ limits
def test_no_more_hospitals_than_the_licence(enforced, tenant_a):
    install(enforced, hospitals=1)
    with pytest.raises(licensing.LicenceLimit):
        provision_hospital(name="Second", admin_email="second@example.test")


def test_no_hospital_at_all_without_a_licence(enforced):
    with pytest.raises(licensing.LicenceLimit):
        provision_hospital(name="First", admin_email="first@example.test")


def test_no_more_staff_accounts_than_the_licence(enforced, user_a, tenant_a):
    install(enforced, users=1)
    User = get_user_model()
    extra = User(email="two@alpha.test", full_name="Two", tenant=tenant_a)
    with pytest.raises(ValidationError, match="licensed for 1 staff accounts"):
        extra.full_clean(exclude=["password"])
    # Editing someone already counted is fine; platform staff are not counted at all.
    user_a.full_clean(exclude=["password"])
    User(email="ops@platform.test", full_name="Ops", is_platform_staff=True).full_clean(exclude=["password"])


def test_turning_an_account_back_on_takes_a_seat(enforced, user_a, tenant_a):
    install(enforced, users=1)
    off = get_user_model().objects.create_user(email="off@alpha.test", full_name="Off", tenant=tenant_a)
    off.is_active = False
    off.save()
    off.is_active = True
    with pytest.raises(ValidationError, match="licensed for 1 staff accounts"):
        off.full_clean(exclude=["password"])


def test_no_more_branches_than_the_licence(enforced, branch_a, tenant_a):
    from apps.masters.models import Branch

    install(enforced, branches=1)
    with tenant_context(tenant_a):
        with pytest.raises(ValidationError, match="licensed for 1 branches"):
            Branch(tenant=tenant_a, name="Second site", code="TWO").full_clean()


# ------------------------------------------------------------------------- the console
def test_the_console_shows_and_installs_a_key(client, enforced, platform_user):
    client.force_login(platform_user)
    page = client.get(reverse("platform:licence")).content.decode()
    assert "No licence" in page
    response = client.post(reverse("platform:licence"), {"key": issue(enforced, users=25)})
    assert response.status_code == 302
    assert licensing.status().state == "active"
    page = client.get(reverse("platform:licence")).content.decode()
    assert "City Hospital" in page
    assert InstalledLicence.objects.get().installed_by == platform_user


def test_the_console_refuses_a_bad_key(client, enforced, platform_user):
    client.force_login(platform_user)
    response = client.post(reverse("platform:licence"), {"key": issue(keys.new_private())})
    assert response.status_code == 200
    assert not InstalledLicence.objects.exists()


def test_hospital_staff_never_see_the_licence_page(client, enforced, admin_a):
    client.force_login(admin_a)
    assert client.get(reverse("platform:licence")).status_code == 403


# ------------------------------------------------------------------------ the commands
def test_issue_and_install_from_the_command_line(enforced, tmp_path):
    signing = tmp_path / "signing.pem"
    signing.write_bytes(keys.private_pem(enforced))
    out = StringIO()
    call_command(
        "issue_licence",
        "--to",
        "Town Clinic",
        "--months",
        "6",
        "--modules",
        "opd,lab",
        "--users",
        "12",
        "--signing-key",
        str(signing),
        stdout=out,
    )
    key = out.getvalue().strip()
    licence = keys.read(key)
    assert (licence.licensee, licence.modules, licence.limit("users"), licence.limit("hospitals")) == (
        "Town Clinic",
        ("lab", "opd"),
        12,
        1,
    )
    assert licence.expires > TODAY + timedelta(days=170)
    call_command("install_licence", key, stdout=StringIO())
    assert licensing.status().licence.licensee == "Town Clinic"


def test_issue_refuses_an_unknown_module(enforced, tmp_path):
    signing = tmp_path / "signing.pem"
    signing.write_bytes(keys.private_pem(enforced))
    with pytest.raises(CommandError):
        call_command(
            "issue_licence", "--to", "X", "--modules", "opd,teleportation", "--signing-key", str(signing)
        )


def test_the_signing_key_is_never_made_inside_the_project(settings):
    with pytest.raises(CommandError):
        call_command("licence_keypair", "--out", str(settings.BASE_DIR / "signing.pem"))


def test_a_keypair_goes_outside_the_project(tmp_path, monkeypatch):
    monkeypatch.setattr(keys, "VENDOR_KEYS", tmp_path / "vendor.pub")
    call_command("licence_keypair", "--out", str(tmp_path / "k" / "signing.pem"), stdout=StringIO())
    private = keys.load_private(tmp_path / "k" / "signing.pem")
    assert keys.public_line(private) in (tmp_path / "vendor.pub").read_text(encoding="utf-8")
    with pytest.raises(CommandError):
        call_command("licence_keypair", "--out", str(tmp_path / "k" / "signing.pem"))


def test_months_land_on_a_real_day():
    from apps.licensing.management.commands.issue_licence import add_months

    assert add_months(date(2027, 1, 31), 1) == date(2027, 2, 28)
    assert add_months(date(2027, 11, 15), 3) == date(2028, 2, 15)
