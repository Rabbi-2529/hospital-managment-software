"""The patient portal: who gets in, whose records they see, and paying from home."""

import re
from datetime import timedelta
from decimal import Decimal as D

from django.urls import reverse
from django.utils import timezone

import pytest

from apps.appointments.models import Appointment
from apps.billing import cash, ledger
from apps.billing.models import Receipt
from apps.core.tenancy import tenant_context
from apps.lab.models import LabOrder, LabResult
from apps.masters.models import PaymentMode
from apps.notifications import wire
from apps.notifications.models import Channel, Notice
from apps.patients.models import Patient
from apps.portal import accounts, gateways, paying
from apps.portal.models import OnlinePayment, PayState, PortalAccount, PortalCode, PortalLink, PortalSetting
from apps.staff.models import Availability, Doctor

from .test_billing import desk  # noqa: F401
from .test_ipd import (  # noqa: F401
    admit,
    doctor,
    make_patient,
    patient,
    sign,
    signed_in_as,
    stay,
    wards,
)
from .test_pharmacy import shop  # noqa: F401

pytestmark = pytest.mark.django_db
PASSWORD = "long-enough-71"
AWAY = "203.0.113.9"


@pytest.fixture
def counting(settings):
    """The tests' own cache remembers nothing, so nothing would ever be too often."""
    from django.core.cache import cache

    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def setting(tenant_a, branch_a):
    with tenant_context(tenant_a):
        yield PortalSetting.objects.create(tenant=tenant_a, is_open=True)


@pytest.fixture
def codes(monkeypatch):
    """The codes that would have been sent."""
    sent = []
    real = accounts.outbox.send_code

    def send(*, channel, to, code):
        sent.append(code)
        return real(channel=channel, to=to, code=code)

    monkeypatch.setattr(accounts.outbox, "send_code", send)
    return sent


@pytest.fixture
def account(tenant_a, setting, patient):  # noqa: F811
    with tenant_context(tenant_a):
        made = PortalAccount(tenant=tenant_a, full_name=patient.full_name, email="rahima@example.test")
        made.set_password(PASSWORD)
        made.save()
        accounts.give_access(made, patient, "self")
        return made


def go(name, *args, slug="alpha"):
    return reverse(f"portal:{name}", args=[slug, *args])


def enter(client, contact="rahima@example.test", password=PASSWORD, slug="alpha"):
    return client.post(go("sign_in", slug=slug), {"contact": contact, "password": password})


@pytest.fixture
def home(client, account):
    """Signed in as the patient."""
    assert enter(client).status_code == 302
    return client


PAGES = ("home", "visits", "book", "papers", "bills", "people", "me")


# ------------------------------------------------------------------- open and closed


def test_it_is_closed_until_somebody_opens_it(client, tenant_a, branch_a):
    assert client.get(go("sign_in")).status_code == 404
    with tenant_context(tenant_a):
        PortalSetting.objects.create(tenant=tenant_a, is_open=True)
    assert client.get(go("sign_in")).status_code == 200
    tenant_a.feature_overrides = {"portal": False}
    tenant_a.save()
    assert client.get(go("sign_in")).status_code == 404


def test_every_page_asks_for_a_sign_in(client, setting):
    for name in PAGES:
        assert client.get(go(name))["Location"] == go("sign_in"), name


def test_a_patient_is_nobody_to_the_staff_side(home):
    for url in (reverse("core:dashboard"), reverse("patients:list"), reverse("billing:home")):
        answer = home.get(url)
        assert answer.status_code == 302 and "portal" not in answer["Location"]


def test_staff_are_nobody_to_the_portal(client, setting, admin_a):
    client.force_login(admin_a)
    assert client.get(go("home"))["Location"] == go("sign_in")


def test_every_page_opens(home, patient):  # noqa: F811
    for name in PAGES:
        answer = home.get(go(name))
        assert answer.status_code == 200, name
        assert "no-store" in answer["Cache-Control"]
    assert patient.full_name in home.get(go("home")).content.decode()


def test_the_hospitals_own_address_leads_to_its_portal(client, setting, settings):
    settings.ALLOWED_HOSTS = [".hms.test"]
    settings.BASE_DOMAIN, settings.TENANT_SUBDOMAINS_ENABLED = "hms.test", True
    assert client.get("/portal/", headers={"host": "alpha.hms.test"})["Location"] == go("home")
    for host in ("nobody.hms.test", "hms.test"):
        assert client.get("/portal/", headers={"host": host}).status_code == 404


# ------------------------------------------------------------------------ an account


def join(client, contact="new@example.test", **extra):
    data = {"full_name": "Karim Uddin", "contact": contact, "password": PASSWORD, **extra}
    return client.post(go("join"), data)


def test_making_an_account_takes_the_code_that_was_sent(client, setting, tenant_a, codes, mailoutbox):
    answer = join(client)
    assert codes[0] in mailoutbox[0].body
    wrong = "000000" if codes[0] != "000000" else "111111"
    assert client.post(answer["Location"], {"code": wrong}).status_code == 400
    assert client.post(answer["Location"], {"code": codes[0]})["Location"] == go("people")
    with tenant_context(tenant_a):
        account = PortalAccount.objects.get()
        assert account.email == "new@example.test" and account.check_password(PASSWORD)
        assert PortalCode.objects.get().password == ""
        assert not account.links.exists()
    assert client.post(answer["Location"], {"code": codes[0]}).status_code in (302, 400)
    assert client.get(go("home"))["Location"] == go("people")


def test_a_code_can_be_guessed_at_five_times(client, setting, codes):
    page = join(client)["Location"]
    for _n in range(accounts.CODE_TRIES):
        client.post(page, {"code": "x"})
    assert client.post(page, {"code": codes[0]}).status_code == 400


def test_an_old_code_is_no_use(client, setting, codes):
    page = join(client)["Location"]
    PortalCode._base_manager.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert client.post(page, {"code": codes[0]}).status_code == 400


def test_nobody_learns_who_has_an_account(client, account, codes):
    """Joining with a contact that has one, or asking for a password for one that has not."""
    taken, free = join(client, contact=account.email), join(client)
    assert taken.status_code == free.status_code == 302
    assert len(codes) == 1
    known = client.post(go("forgot"), {"contact": account.email})
    unknown = client.post(go("forgot"), {"contact": "who@example.test"})
    assert known.status_code == unknown.status_code == 302
    assert client.get(unknown["Location"]).status_code == 200
    assert (
        enter(client, password="wrong").content.decode().count("does not match")
        == enter(client, contact="who@example.test").content.decode().count("does not match")
        == 1
    )


def test_where_it_is_turned_off_a_code_from_the_desk_opens_an_account(  # noqa: PLR0913
    client, setting, tenant_a, admin_a, codes, patient  # noqa: F811
):
    setting.allow_joining = False
    setting.save()
    assert join(client).status_code == 400
    assert join(client, invite="AAAA-BBBB").status_code == 400
    assert codes == []
    with tenant_context(tenant_a):
        code = accounts.invite(patient, "self", actor=admin_a)
    page = join(client, invite=code)["Location"]
    client.post(page, {"code": codes[0]})
    assert client.post(go("people"), {"action": "invite", "code": code})["Location"] == go("home")


def test_a_new_password_signs_every_other_device_out(client, home, account, codes):
    from django.test import Client

    other = Client()
    page = other.post(go("forgot"), {"contact": account.email})["Location"]
    assert other.post(page, {"code": codes[0], "password": "short"}).status_code == 400
    assert other.post(page, {"code": codes[0], "password": "another-long-82"}).status_code == 302
    assert other.get(go("home")).status_code == 200
    assert home.get(go("home"))["Location"] == go("sign_in")


def test_guessing_a_password_locks_the_account(client, account):
    for _n in range(accounts.WRONG_TRIES):
        enter(client, password="wrong")
    assert enter(client).status_code == 400
    PortalAccount._base_manager.update(locked_until=timezone.now() - timedelta(seconds=1))
    assert enter(client).status_code == 302


def test_guessing_at_somebody_who_is_not_there_looks_the_same(client, account, counting):
    tries = range(accounts.WRONG_TRIES + 1)
    real = [enter(client, password="wrong").content.decode().count("quarter of an hour") for _n in tries]
    none = [
        enter(client, contact="who@example.test").content.decode().count("quarter of an hour") for _n in tries
    ]
    assert real == none and real[-1] == 1


def test_it_cannot_be_used_to_flood_somebody_with_texts(client, setting, codes, counting):
    for _n in range(5):
        join(client)
    assert len(codes) == 3


def test_a_stopped_account_is_out_at_once(home, account):
    PortalAccount._base_manager.update(is_active=False)
    assert home.get(go("home"))["Location"] == go("sign_in")
    assert enter(home).status_code == 400


def test_the_same_session_is_worth_nothing_at_another_hospital(home, tenant_b, branch_b):
    with tenant_context(tenant_b):
        PortalSetting.objects.create(tenant=tenant_b, is_open=True)
    assert home.get(go("home", slug="beta"))["Location"] == go("sign_in", slug="beta")


def test_it_signs_out_by_itself(home):
    session = home.session
    session["portal"] = {**session["portal"], "at": session["portal"]["at"] - 31 * 60}
    session.save()
    assert home.get(go("home"))["Location"] == go("sign_in")


# --------------------------------------------------------------------- whose records


@pytest.fixture
def other(tenant_a, branch_a):
    """Somebody else here, on the same family telephone."""
    with tenant_context(tenant_a):
        found = make_patient(tenant_a, branch_a, "Somebody Else")
        Patient.objects.filter(pk=found.pk).update(
            full_name="Somebody Else",
            email="rahima@example.test",
            dob_is_estimated=False,
            date_of_birth=timezone.localdate() - timedelta(days=365 * 40),
        )
        return Patient.objects.get(pk=found.pk)


def claim(client, who, **extra):
    data = {"action": "claim", "relation": "self", "mrn": who.mrn, "date_of_birth": who.date_of_birth}
    return client.post(go("people"), {**data, **extra})


@pytest.fixture
def newcomer(client, tenant_a, setting):
    with tenant_context(tenant_a):
        made = PortalAccount(tenant=tenant_a, full_name="New", email="rahima@example.test")
        made.set_password(PASSWORD)
        made.save()
    enter(client)
    return client


def test_claiming_a_record_takes_the_number_the_birthday_and_the_contact(newcomer, tenant_a, other):
    assert claim(newcomer, other, date_of_birth="1990-01-01").status_code == 400
    assert claim(newcomer, other, mrn="NOPE").status_code == 400
    assert claim(newcomer, other, relation="spouse").status_code == 400
    Patient._base_manager.filter(pk=other.pk).update(email="else@example.test")
    assert claim(newcomer, other).status_code == 400
    Patient._base_manager.filter(pk=other.pk).update(email="Rahima@Example.test")
    assert claim(newcomer, other).status_code == 302
    assert "Somebody Else" in newcomer.get(go("home")).content.decode()


def test_a_guessed_birthday_on_the_record_proves_nothing(newcomer, other):
    Patient._base_manager.filter(pk=other.pk).update(dob_is_estimated=True)
    assert claim(newcomer, other).status_code == 400


def test_claims_run_out(newcomer, other, counting):
    for _n in range(6):
        claim(newcomer, other, date_of_birth="1990-01-01")
    assert claim(newcomer, other).status_code == 400


def test_a_code_from_the_desk_works_once(newcomer, tenant_a, other, admin_a, account_maker):
    with tenant_context(tenant_a):
        code = accounts.invite(other, "spouse", actor=admin_a)
        second = account_maker("second@example.test")
    assert newcomer.post(go("people"), {"action": "invite", "code": code.lower()}).status_code == 302
    with tenant_context(tenant_a):
        with pytest.raises(accounts.PortalError):
            accounts.use_invite(second, code)
        link = PortalLink.objects.get()
        assert link.relation == "spouse" and link.added_by == admin_a


@pytest.fixture
def account_maker(tenant_a):
    def make(email):
        return PortalAccount.objects.create(tenant=tenant_a, full_name="X", email=email, password="!")

    return make


def test_a_parent_sees_a_child_until_the_child_is_grown_up(tenant_a, account, other):
    with tenant_context(tenant_a):
        with pytest.raises(accounts.PortalError):
            accounts.give_access(account, other, "child")
        today = timezone.localdate()
        other.date_of_birth = today - timedelta(days=365 * 10)
        link = accounts.give_access(account, other, "child")
        assert link.until.year - other.date_of_birth.year == 18
        PortalLink.objects.filter(pk=link.pk).update(until=today)
        assert other.pk not in account.links.standing().values_list("patient", flat=True)


def test_a_new_patient_registers_themselves(newcomer, tenant_a, admin_a):
    data = {"action": "new", "relation": "self", "full_name": "Brand New", "gender": "female"}
    assert newcomer.post(go("people"), {**data, "date_of_birth": "1990-05-04"}).status_code == 302
    with tenant_context(tenant_a):
        made = Patient.objects.get(full_name="Brand New")
        assert made.mrn and made.email == "rahima@example.test"
    child = {**data, "relation": "child", "full_name": "Small One"}
    assert newcomer.post(go("people"), {**child, "date_of_birth": "1990-05-04"}).status_code == 400
    born = timezone.localdate() - timedelta(days=700)
    assert newcomer.post(go("people"), {**child, "date_of_birth": born}).status_code == 302
    newcomer.post(go("people"), {"action": "choose", "patient": made.pk})
    assert newcomer.get(go("home")).context["person"] == made


def test_choosing_somebody_who_is_not_theirs_is_refused(home, other):
    assert home.post(go("people"), {"action": "choose", "patient": other.pk}).status_code == 404


# --------------------------------------------------------------------------- papers


@pytest.fixture
def papers(desk, patient, other):  # noqa: F811
    """A released report and an issued bill for the patient, and the same for somebody else."""

    def for_one(who):
        order = desk.test(who=who)
        LabOrder.objects.filter(pk=order.pk).update(status="released", released_at=timezone.now())
        bill = ledger.open_bill(who, branch=desk.branch, actor=desk.cashier)
        ledger.add_service(bill, service=desk.service(price="1000"))
        ledger.issue(desk.again(bill), actor=desk.cashier)
        bill = desk.again(bill)
        receipt = desk.pay(bill, "100")
        return {"lab": order.pk, "bill": bill.pk, "receipt": receipt.pk}

    return for_one(patient), for_one(other)


def test_their_own_papers_open_and_nobody_elses_exist(home, papers):
    mine, theirs = papers
    for name, pk in mine.items():
        assert home.get(go(name, pk)).status_code == 200, name
    for name, pk in theirs.items():
        assert home.get(go(name, pk)).status_code == 404, name
    assert home.post(go("pay", theirs["bill"])).status_code == 404
    listed = home.get(go("papers")).content.decode() + home.get(go("bills")).content.decode()
    assert go("lab", mine["lab"]) in listed and go("lab", theirs["lab"]) not in listed
    assert go("bill", mine["bill"]) in listed and go("bill", theirs["bill"]) not in listed


def test_access_that_is_taken_away_ends_at_once(home, papers, account):
    PortalLink._base_manager.all().delete()
    assert home.get(go("lab", papers[0]["lab"])).status_code == 404


def test_a_report_that_is_not_released_does_not_exist(home, desk, patient):  # noqa: F811
    order = desk.test()
    assert home.get(go("lab", order.pk)).status_code == 404
    draft = desk.bill("500")
    assert home.get(go("bill", draft.pk)).status_code == 404


def test_a_critical_result_is_for_the_doctor_to_tell(home, papers, setting, tenant_a, monkeypatch):
    monkeypatch.setattr(LabOrder, "has_critical", True)
    page = go("lab", papers[0]["lab"])
    assert "go through it with you" in home.get(page).content.decode()
    assert "Please ring us" in home.get(go("papers")).content.decode()
    assert page not in home.get(go("papers")).content.decode()
    setting.show_critical = True
    setting.save()
    assert "go through it with you" not in home.get(page).content.decode()


def test_what_a_critical_result_is(desk):  # noqa: F811
    """The portal leans on this property, so it has to be true of a real result."""
    from apps.lab.models import LabParameter

    order = desk.test()
    test = order.items.get().test
    parameter = LabParameter.objects.create(tenant=desk.tenant, test=test, name="K", code="K")
    LabResult.objects.create(tenant=desk.tenant, order=order, test=test, parameter=parameter, flag="HH")
    assert desk.again(order).has_critical


# --------------------------------------------------------------------- appointments


@pytest.fixture
def clinic(tenant_a, branch_a, doctor):  # noqa: F811
    with tenant_context(tenant_a):
        for weekday in range(7):
            Availability.objects.create(
                tenant=tenant_a,
                doctor=doctor,
                branch=branch_a,
                weekday=weekday,
                starts_at="10:00",
                ends_at="11:00",
            )
        Doctor.objects.filter(pk=doctor.pk).update(show_on_website=True, slot_minutes=15)
        return Doctor.objects.get(pk=doctor.pk)


def free(client, doctor, days=2):  # noqa: F811
    day = timezone.localdate() + timedelta(days=days)
    page = client.get(go("book_doctor", doctor.pk), {"day": day.isoformat()}).content.decode()
    return re.findall(r'name="start" value="([^"]+)"', page)


def test_booking_a_time_that_is_free(home, clinic, tenant_a, patient):  # noqa: F811
    start = free(home, clinic)[0]
    assert home.post(go("book_doctor", clinic.pk), {"start": start}).status_code == 302
    with tenant_context(tenant_a):
        visit = Appointment.objects.get()
        assert visit.source == "online" and visit.patient == patient
        assert visit.fee == clinic.fee_for(visit.visit_kind)
    assert start not in free(home, clinic)
    assert home.post(go("book_doctor", clinic.pk), {"start": start}).status_code == 400
    assert home.post(go("visits"), {"appointment": visit.pk}).status_code == 302
    visit.refresh_from_db()
    assert visit.status == "cancelled"


@pytest.mark.parametrize("when", ["", "rubbish", "2020-01-01T10:00:00+06:00"])
def test_only_a_time_that_is_offered_can_be_booked(home, clinic, when):
    assert home.post(go("book_doctor", clinic.pk), {"start": when}).status_code == 400
    far = timezone.localtime() + timedelta(days=60)
    start = far.replace(hour=10, minute=0, second=0, microsecond=0).isoformat()
    assert home.post(go("book_doctor", clinic.pk), {"start": start}).status_code == 400


def test_a_doctor_who_is_not_shown_cannot_be_booked(home, clinic):
    Doctor._base_manager.update(show_on_website=False)
    assert home.get(go("book_doctor", clinic.pk)).status_code == 404


def test_not_too_many_at_once_and_not_at_the_last_minute(home, clinic, setting, tenant_a):
    setting.most_open, setting.cancel_hours = 1, 200
    setting.save()
    first, second = free(home, clinic, 2)[0], free(home, clinic, 3)[0]
    assert home.post(go("book_doctor", clinic.pk), {"start": first}).status_code == 302
    assert home.post(go("book_doctor", clinic.pk), {"start": second}).status_code == 400
    with tenant_context(tenant_a):
        visit = Appointment.objects.get()
    home.post(go("visits"), {"appointment": visit.pk})
    visit.refresh_from_db()
    assert visit.status != "cancelled"


def test_nobody_cancels_somebody_elses(home, desk, other, tenant_a, doctor):  # noqa: F811
    visit = desk.visit()
    Appointment.objects.filter(pk=visit.pk).update(patient=other, start_at=timezone.now() + timedelta(days=5))
    assert home.post(go("visits"), {"appointment": visit.pk}).status_code == 404


# --------------------------------------------------------------------------- paying


class Company:
    """Stands in for the payment company."""

    def __init__(self):
        self.started, self.said = [], {}

    def request(self, method, url, *, fields=None, headers=None):
        if url.endswith("/gwprocess/v4/api.php"):
            self.started.append(fields)
            text = (
                '{"status": "SUCCESS", "sessionkey": "S1", '
                '"GatewayPageURL": "https://sandbox.sslcommerz.com/pay/1"}'
            )
            return wire.Answer(200, text)
        import json

        rows = [self.said] if self.said else []
        return wire.Answer(200, json.dumps({"APIConnect": "DONE", "element": rows}))

    def paid(self, amount="900.00", **extra):
        self.said = {
            "status": "VALID",
            "amount": amount,
            "currency_type": "BDT",
            "bank_tran_id": "BANK1",
            "risk_level": "0",
            **extra,
        }


@pytest.fixture
def company(monkeypatch, setting, tenant_a):
    found = Company()
    monkeypatch.setattr(wire, "request", found.request)
    with tenant_context(tenant_a):
        setting.pay_by, setting.pay_account, setting.pay_secret = "sslcommerz", "store", "s-e-c"
        setting.pay_mode = PaymentMode.objects.filter(kind="mobile").first()
        setting.save()
    return found


@pytest.fixture
def started(home, papers, company):
    """Gone to the company's page to pay what is left of the bill: 900."""
    answer = home.post(go("pay", papers[0]["bill"]), {"amount": "1"})
    assert answer["Location"] == "https://sandbox.sslcommerz.com/pay/1"
    return OnlinePayment._base_manager.get()


def test_the_amount_is_the_bills_and_says_nothing_medical(started, company, home):
    sent = company.started[0]
    assert sent["total_amount"] == "900.00" and started.amount == D("900")
    assert sent["product_name"] == started.bill.number
    assert "/payment/" in sent["success_url"]


def test_coming_back_is_not_proof_of_paying(started, home, client):
    """Opening the address they are sent back to does nothing until the company agrees."""
    back = go("back", started.reference)
    home.post(back, {"status": "VALID", "amount": "900.00"})
    started.refresh_from_db()
    assert started.state == PayState.STARTED
    assert "not heard" in home.get(go("payment", started.reference)).content.decode()


def test_a_payment_becomes_one_receipt_however_often_it_is_reported(  # noqa: PLR0913
    started, company, home, tenant_a, desk, papers  # noqa: F811
):
    from django.test import Client

    company.paid()
    stranger = Client(enforce_csrf_checks=True)
    back = go("back", started.reference)
    assert stranger.post(f"{back}?ipn=1").content == b"ok"
    for _n in range(3):
        home.get(back)
    started.refresh_from_db()
    assert started.state == PayState.PAID
    assert started.receipt.amount == D("900") and started.receipt.shift is None
    assert Receipt.objects.filter(bill=papers[0]["bill"]).count() == 2
    assert desk.again(started.bill).due == 0
    assert home.get(go("receipt", started.receipt_id)).status_code == 200
    # It went nowhere near the drawer.
    assert desk.shift.receipts.filter(pk=started.receipt_id).count() == 0
    assert stranger.get(go("payment", started.reference))["Location"] == go("sign_in")


@pytest.mark.parametrize(
    "said",
    [{"amount": "9.00"}, {"currency_type": "USD"}, {"risk_level": "1"}],
    ids=["less", "dollars", "risk"],
)
def test_what_does_not_add_up_is_held_for_somebody_to_look_at(started, company, home, said, admin_a):
    company.paid(**said)
    home.get(go("back", started.reference))
    started.refresh_from_db()
    assert started.state == PayState.HELD and started.receipt is None and started.error
    assert Notice.objects.get(user=admin_a).url == started.get_absolute_url()
    if "currency_type" in said:
        with pytest.raises(gateways.PaymentError):
            paying.accept(started, actor=admin_a)
    else:
        done = paying.accept(started, actor=admin_a)
        assert done.receipt.amount == D(said.get("amount", "900.00"))
        with pytest.raises(gateways.PaymentError):
            paying.accept(started, actor=admin_a)


def test_money_for_a_bill_paid_meanwhile_is_kept_for_them(
    started, company, desk, home, patient  # noqa: F811
):
    desk.pay(desk.again(started.bill), "900")
    company.paid()
    home.get(go("back", started.reference))
    started.refresh_from_db()
    assert started.state == PayState.PAID and started.receipt.kind == "deposit"
    assert [row.left for row in cash.deposits_held(patient)] == [D("900")]


def test_a_browser_that_closed_on_the_way_back(started, company, tenant_a):
    company.paid()
    OnlinePayment._base_manager.update(created_at=timezone.now() - timedelta(minutes=10))
    assert paying.settle_open(tenant_a) == 1
    assert paying.settle_open(tenant_a) == 0


def test_one_nobody_finished_is_closed_after_a_day(started, tenant_a):
    OnlinePayment._base_manager.update(created_at=timezone.now() - timedelta(hours=25))
    paying.settle_open(tenant_a)
    started.refresh_from_db()
    assert started.state == PayState.FAILED


def test_a_page_that_is_not_the_companys_is_not_gone_to():
    with pytest.raises(gateways.PaymentError):
        gateways._their_page("https://sslcommerz.com.evil.example/pay", "sslcommerz.com")
    with pytest.raises(gateways.PaymentError):
        gateways._their_page("http://pay.sslcommerz.com", "sslcommerz.com")


def test_stripe_is_asked_in_the_smallest_coin(monkeypatch, setting, tenant_a, papers, account):
    asked = []

    def request(method, url, *, fields=None, headers=None):
        asked.append(fields)
        ref = OnlinePayment._base_manager.get().reference.hex
        if method == "POST":
            return wire.Answer(200, '{"id": "cs_1", "url": "https://checkout.stripe.com/c/1"}')
        return wire.Answer(
            200,
            f'{{"client_reference_id": "{ref}", "payment_status": "paid", "currency": "bdt", '
            '"amount_total": 90000, "payment_intent": "pi_1"}',
        )

    monkeypatch.setattr(wire, "request", request)
    setting.pay_by, setting.pay_secret = "stripe", "sk"
    setting.pay_mode = PaymentMode.objects.filter(kind="card").first()
    setting.save()
    from apps.billing.models import Bill

    bill = Bill.objects.get(pk=papers[0]["bill"])
    page = paying.start(account=account, bill=bill, back=lambda row: "https://x/back")
    assert page.startswith("https://checkout.stripe.com/")
    assert asked[0]["line_items[0][price_data][unit_amount]"] == "90000"
    done = paying.settle(OnlinePayment.objects.get())
    assert done.state == PayState.PAID and done.receipt.amount == D("900") and done.their_ref == "pi_1"


def test_money_that_came_online_is_not_struck_out_like_cash(started, company, home, admin_a):
    company.paid()
    home.get(go("back", started.reference))
    started.refresh_from_db()
    from apps.billing.charges import BillingError

    with pytest.raises(BillingError):
        cash.void_receipt(started.receipt, reason="x", actor=admin_a)


# ------------------------------------------------------------------- their own details


def test_they_put_their_address_right_and_nothing_else(home, patient, tenant_a):  # noqa: F811
    home.post(
        go("me"), {"action": "address", "address": "12 Lake Road", "full_name": "X", "phone": "1", "mrn": "Z"}
    )
    was = patient.full_name, patient.phone, patient.mrn
    patient.refresh_from_db()
    assert patient.address == "12 Lake Road"
    assert (patient.full_name, patient.phone, patient.mrn) == was
    home.post(go("me"), {"action": "choices", "email": "on"})
    with tenant_context(tenant_a):
        assert not Patient.objects.get(pk=patient.pk).contact_choice.allows(Channel.SMS, "dues")


def test_changing_the_password_needs_the_old_one(home):
    new = {"action": "password", "password": "another-long-82"}
    assert home.post(go("me"), {**new, "old": "wrong"}).status_code == 400
    assert home.post(go("me"), {**new, "old": PASSWORD}).status_code == 302
    assert home.get(go("home")).status_code == 200


def test_a_hospital_that_has_not_paid_lets_nobody_post(home, tenant_a, clinic, monkeypatch):
    from apps.tenants.models import Tenant

    monkeypatch.setattr(Tenant, "is_read_only", True)
    home.post(go("me"), {"action": "address", "address": "Changed"})
    with tenant_context(tenant_a):
        assert not Patient.objects.filter(address="Changed").exists()
    assert home.post(go("sign_out")).status_code == 302


# ---------------------------------------------------------------------- the staff side


def test_the_desk_gives_a_code_and_takes_access_away(signed_in_as, account, patient, tenant_a):  # noqa: F811
    client = signed_in_as("Receptionist")
    page = reverse("online:patient", args=[patient.pk])
    assert client.get(page).status_code == 200
    shown = client.post(page, {"relation": "parent"}).content.decode()
    assert re.search(r"[2-9A-Z]{4}-[2-9A-Z]{4}", shown)
    with tenant_context(tenant_a):
        link = PortalLink.objects.get()
    assert client.post(page, {"action": "unlink", "link": link.pk}).status_code == 302
    with tenant_context(tenant_a):
        assert not PortalLink.objects.exists()


def test_stopping_an_account(client, admin_a, account):
    client.force_login(admin_a)
    page = reverse("online:account", args=[account.pk])
    assert client.get(page).status_code == 200
    client.post(page, {"action": "stop"})
    account.refresh_from_db()
    assert not account.is_active


def test_the_lists_open(client, admin_a, started):
    client.force_login(admin_a)
    for url in (
        reverse("online:accounts"),
        reverse("online:accounts_data"),
        reverse("online:payments"),
        reverse("online:payments_data"),
        reverse("online:payment", args=[started.pk]),
        reverse("online:settings"),
    ):
        answer = client.get(url)
        assert answer.status_code == 200, url
        assert "s-e-c" not in answer.content.decode()


def test_settings_keep_the_key_and_ask_again_when_the_company_changes(client, admin_a, company, setting):
    client.force_login(admin_a)
    page = reverse("online:settings")
    data = {
        "is_open": "on",
        "days_ahead": 10,
        "most_open": 2,
        "cancel_hours": 1,
        "currency": "bdt",
        "pay_by": "sslcommerz",
        "pay_account": "store",
        "pay_mode": setting.pay_mode_id,
    }
    assert client.post(page, data).status_code == 302
    setting.refresh_from_db()
    assert setting.pay_secret == "s-e-c" and setting.currency == "BDT" and setting.days_ahead == 10
    assert client.post(page, {**data, "pay_live": "on"}).status_code == 400


@pytest.mark.parametrize(
    ("role", "name", "status"),
    [
        ("Nurse", "accounts", 403),
        ("Receptionist", "accounts", 200),
        ("Receptionist", "settings", 403),
        ("Cashier", "payments", 200),
        ("Doctor", "payments", 403),
    ],
)
def test_who_sees_what(signed_in_as, role, name, status):  # noqa: F811
    assert signed_in_as(role).get(reverse(f"online:{name}")).status_code == status


def test_the_cashier_cannot_accept_a_held_payment(signed_in_as, started):  # noqa: F811
    page = reverse("online:payment", args=[started.pk])
    assert signed_in_as("Cashier").post(page, {"action": "accept"}).status_code == 403


# ---------------------------------------------------------------------- where they come from


def test_the_address_somebody_comes_from_is_not_what_they_say_it_is(rf, settings):
    from apps.core.throttle import address_of

    request = rf.get("/", headers={"X-Forwarded-For": f"1.1.1.1, {AWAY}"}, REMOTE_ADDR="10.0.0.1")
    assert address_of(request) == "10.0.0.1"
    settings.TRUSTED_PROXIES = 1
    assert address_of(request) == AWAY
