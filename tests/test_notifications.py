"""Messages to patients, the gateways they go through, and the bell."""

import socket
from datetime import timedelta
from decimal import Decimal as D

from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

import pytest

from apps.appointments import services as booking
from apps.billing import ledger
from apps.core.events import announce
from apps.core.tenancy import tenant_context
from apps.masters.models import DiscountReason
from apps.notifications import channels, daily, outbox, staff, wire
from apps.notifications.models import (
    Channel,
    ContactChoice,
    Gateway,
    Message,
    MessageState,
    MessageTemplate,
    Notice,
)
from apps.notifications.wording import EVENTS, fill, sms_parts, unknown_words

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


class Wire:
    """Stands in for the outside world. Nothing in these tests leaves the machine."""

    def __init__(self):
        self.asked, self.answer, self.error = [], wire.Answer(200, '{"sid": "SM1", "ok": true}'), None

    def request(self, method, url, *, fields=None, headers=None):
        self.asked.append({"url": url, "fields": fields or {}, "headers": headers or {}})
        if self.error:
            raise self.error
        return self.answer


@pytest.fixture
def net(monkeypatch):
    found = Wire()
    monkeypatch.setattr(wire, "request", found.request)
    return found


@pytest.fixture
def sms(tenant_a, net):
    with tenant_context(tenant_a):
        yield Gateway.objects.create(
            tenant=tenant_a,
            channel="sms",
            provider="web",
            url="https://sms.example.com/send",
            sender="ALPHA",
            secret="k-e-y",
            fields="api_key={secret}\nnumber={to}\nmessage={text}\nfrom={sender}",
            good_answer="ok",
        )


def hello(patient, channel=Channel.SMS, event="report_ready", **extra):  # noqa: F811
    return outbox.write(event, channel, patient=patient, values={"report": "x", "number": "1"}, **extra)


# --------------------------------------------------------------------- the wording


def test_a_template_takes_words_and_nothing_else():
    assert fill("Dear {patient},  {nothing}!", {"patient": "{hospital}"}) == "Dear {hospital}, !"
    assert fill("{patient.__class__}", {"patient": "x"}) == "{patient.__class__}"
    assert unknown_words("birthday", "{patient} {doctor}") == ["doctor"]


def test_no_standard_message_says_anything_it_cannot_fill():
    for event in EVENTS.values():
        assert unknown_words(event.key, event.subject + event.body) == []


def test_the_cost_of_a_text_is_counted_the_way_the_network_does():
    assert [sms_parts("a" * n) for n in (160, 161, 306, 307)] == [1, 2, 2, 3]
    assert [sms_parts("আ" * n) for n in (70, 71, 134, 135)] == [1, 2, 2, 3]
    assert sms_parts("{" * 81) == 2


@pytest.mark.parametrize(
    "number", ["01712345678", "+880 1712-345678", "8801712345678", "008801712345678", "1712345678"]
)
def test_one_telephone_however_it_is_written(number):
    assert channels.international(number) == "8801712345678"


# -------------------------------------------------------------------------- sending


def test_a_text_goes_through_the_hospitals_own_gateway(sms, net, patient):  # noqa: F811
    message = outbox.deliver(hello(patient))
    assert message.state == MessageState.SENT and message.sent_at
    fields = net.asked[0]["fields"]
    assert fields["api_key"] == "k-e-y" and fields["message"] == message.body
    assert fields["number"].startswith("880")
    outbox.deliver(message)
    assert len(net.asked) == 1


def test_a_company_that_says_no_with_a_200_is_not_believed(sms, net, patient):  # noqa: F811
    net.answer = wire.Answer(200, "Error: wrong key k-e-y")
    message = outbox.deliver(hello(patient))
    assert message.state == MessageState.FAILED
    assert "wrong key" in message.error and "k-e-y" not in message.error


def test_a_gateway_that_is_down_is_tried_again_and_then_given_up(sms, net, tenant_a, patient):  # noqa: F811
    net.error = wire.WireError("refused")
    message = hello(patient)
    for _n in range(6):
        Message.objects.update(send_at=timezone.now() - timedelta(minutes=1))
        outbox.send_waiting(tenant_a)
    message.refresh_from_db()
    assert message.state == MessageState.FAILED and message.tries == len(outbox.WAITS) + 1
    net.error = None
    assert outbox.send_again(message).state == MessageState.SENT


def test_what_may_have_arrived_is_not_sent_twice(sms, net, patient):  # noqa: F811
    net.error = wire.WireError("timed out", maybe=True)
    message = outbox.deliver(hello(patient))
    assert message.state == MessageState.FAILED and "may have arrived" in message.error


def test_whatsapp_goes_by_twilio(tenant_a, net, patient):  # noqa: F811
    with tenant_context(tenant_a):
        Gateway.objects.create(
            tenant=tenant_a, channel="whatsapp", provider="twilio", account="AC1", secret="s", sender="+1555"
        )
        MessageTemplate.objects.create(
            tenant=tenant_a, event="report_ready", channel="whatsapp", body="Ready, {patient}"
        )
        message = outbox.deliver(hello(patient, Channel.WHATSAPP))
    assert message.reference == "SM1"
    assert net.asked[0]["url"].startswith("https://api.twilio.com/")
    assert net.asked[0]["fields"]["To"].startswith("whatsapp:+880")


def test_one_hospital_never_uses_anothers_gateway(sms, tenant_b):
    with tenant_context(tenant_b):
        assert not channels.can_send(Channel.SMS)


# ----------------------------------------------------------------- what is not sent


def test_what_cannot_go_is_written_down_with_the_reason(tenant_a, patient):  # noqa: F811
    with tenant_context(tenant_a):
        message = hello(patient)
        assert message.state == MessageState.SKIPPED and "gateway" in message.error


def test_somebody_who_asked_not_to_be_sent_texts_is_not(sms, tenant_a, patient):  # noqa: F811
    ContactChoice.objects.create(tenant=tenant_a, patient=patient, sms=False)
    patient.refresh_from_db()
    assert hello(patient).state == MessageState.SKIPPED


def test_nothing_goes_to_somebody_who_has_died(sms, patient):  # noqa: F811
    patient.is_deceased = True
    assert hello(patient) is None


def test_the_same_thing_is_said_once(sms, patient):  # noqa: F811
    assert hello(patient, key="lab:1").pk == hello(patient, key="lab:1").pk


def test_a_hospital_can_change_the_words_or_stop_the_message(sms, tenant_a, patient):  # noqa: F811
    own = MessageTemplate.objects.create(
        tenant=tenant_a, event="report_ready", channel="sms", body="Come, {patient}"
    )
    assert hello(patient).body == f"Come, {patient.full_name}"
    own.is_active = False
    own.save()
    assert hello(patient) is None


def test_a_code_is_sent_whole_and_kept_hidden(sms, net, tenant_a):
    message = outbox.send_code(channel=Channel.SMS, to="8801711000111", code="482913")
    assert "482913" in net.asked[0]["fields"]["message"]
    message.refresh_from_db()
    assert "482913" not in message.body and not message.can_go_again


# -------------------------------------------------------- the address that was typed


@pytest.mark.parametrize("url", ["http://sms.example.com", "https://user:pw@sms.example.com", "ftp://x", ""])
def test_only_https_is_spoken(url):
    with pytest.raises(wire.WireError):
        wire.request("POST", url, fields={})


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "10.1.2.3", "169.254.169.254", "192.168.1.1", "::1", "100.64.0.1", "0.0.0.0"]
)
def test_a_gateway_cannot_be_one_of_our_own_machines(monkeypatch, address):
    """One public address among them does not excuse a private one."""

    def lookup(host, port, **_kwargs):
        return [(0, 0, 0, "", (found, port)) for found in ("93.184.216.34", address)]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    with pytest.raises(wire.WireError):
        wire.request("POST", "https://sms.example.com/send", fields={})


# --------------------------------------------------------------------- what happens


def test_an_appointment_is_confirmed_but_not_to_somebody_at_the_desk(sms, desk):  # noqa: F811
    for source, count in (("walk_in", 0), ("phone", 1)):
        announce("appointment_booked", desk.visit(source=source))
        assert Message.objects.filter(event="appointment_booked", channel="sms").count() == count


def test_a_report_that_is_ready_says_so_and_not_what_is_in_it(sms, tenant_a, patient, desk):  # noqa: F811
    order = desk.test()
    announce("lab_released", order)
    message = Message.objects.get(channel="sms")
    assert order.number in message.body and "CBC" not in message.body


def test_a_listener_that_breaks_changes_nothing(sms, desk, monkeypatch, settings):  # noqa: F811
    settings.EVENTS_RAISE = False

    def broken(*_args, **_kwargs):
        raise RuntimeError

    monkeypatch.setattr(outbox, "queue", broken)
    announce("appointment_booked", desk.visit())
    assert Message.objects.count() == 0


def test_a_cancelled_appointment_is_not_reminded_of(sms, net, desk, doctor, patient):  # noqa: F811
    """The gateway was down when it was due, and back up after it was cancelled."""
    from apps.appointments.models import Reminder

    visit = desk.visit()
    type(visit).objects.filter(pk=visit.pk).update(start_at=timezone.now() + timedelta(hours=2))
    Reminder.objects.create(
        tenant=desk.tenant,
        appointment=visit,
        channel="sms",
        to=patient.phone,
        send_at=timezone.now() - timedelta(minutes=1),
        body="-",
    )
    net.error = wire.WireError("refused")
    call_command("send_messages")
    assert Reminder.objects.get().state == "queued"
    net.error = None
    visit.refresh_from_db()
    booking.cancel(visit, reason="x")
    Message.objects.filter(event="appointment_reminder").update(send_at=timezone.now() - timedelta(minutes=1))
    call_command("send_messages")
    assert not Message.objects.filter(event="appointment_reminder", state="sent").exists()


def test_birthdays_and_debts_only_where_the_hospital_chose_them(sms, tenant_a, patient, desk):  # noqa: F811
    today = timezone.localdate()
    patient.date_of_birth = today.replace(year=today.year - 30, day=min(today.day, 28))
    patient.save()
    day = patient.date_of_birth.replace(year=today.year)
    bill = ledger.issue(desk.bill("1000"), actor=desk.cashier)
    type(bill).objects.filter(pk=bill.pk).update(issued_at=timezone.now() - timedelta(days=8))
    daily.run(tenant_a, day)
    assert Message.objects.count() == 0
    for event in ("birthday", "dues"):
        MessageTemplate.objects.create(tenant=tenant_a, event=event, channel="sms", body=EVENTS[event].body)
    for _n in range(2):
        daily.birthdays(day)
        daily.unpaid_bills(today)
    assert Message.objects.filter(event="birthday").count() == 1
    dues = Message.objects.get(event="dues")
    assert "1,000.00" in dues.body
    desk.pay(bill, "1000")
    daily.unpaid_bills(today + timedelta(days=14))
    assert Message.objects.filter(event="dues").count() == 1


# -------------------------------------------------------------------------- the bell


def test_whoever_can_approve_a_discount_hears_of_it(client, desk, admin_a):  # noqa: F811
    bill = desk.bill("1000")
    reason = DiscountReason.objects.create(
        tenant=desk.tenant, name="Friend", code="XF", max_percent=90, needs_approval=True
    )
    ledger.ask_discount(bill, reason=reason, amount=D("600"), actor=desk.cashier)
    notice = Notice.objects.get(user=admin_a)
    client.force_login(admin_a)
    page = client.get(reverse("core:dashboard")).content.decode()
    assert notice.text in page
    answer = client.get(reverse("notifications:notice", args=[notice.pk]))
    assert answer["Location"] == bill.get_absolute_url()
    notice.refresh_from_db()
    assert notice.read_at


def test_one_line_until_it_is_read(tenant_a, admin_a):
    with tenant_context(tenant_a):
        staff.tell([admin_a], "3 low", key="low")
        staff.tell([admin_a], "5 low", key="low")
        assert Notice.objects.get().text == "5 low"


def test_nobody_opens_somebody_elses_notice(signed_in_as, tenant_a, admin_a):  # noqa: F811
    with tenant_context(tenant_a):
        staff.tell([admin_a], "Private")
        notice = Notice.objects.get()
    client = signed_in_as("Nurse")
    assert client.get(reverse("notifications:notice", args=[notice.pk])).status_code == 404
    assert "Private" not in client.get(reverse("notifications:notices")).content.decode()


# ------------------------------------------------------------------------- the pages


def test_the_pages_open_and_the_key_is_never_shown(client, sms, admin_a, patient):  # noqa: F811
    message = outbox.deliver(hello(patient))
    client.force_login(admin_a)
    for url in (
        reverse("notifications:messages"),
        reverse("notifications:messages_data"),
        reverse("notifications:message", args=[message.pk]),
        reverse("notifications:wording"),
        reverse("notifications:wording_edit", args=["report_ready", "sms"]),
        reverse("notifications:gateways"),
        *[reverse("notifications:gateway", args=[channel]) for channel in Channel],
        reverse("notifications:patient", args=[patient.pk]),
        reverse("notifications:notices"),
    ):
        answer = client.get(url)
        assert answer.status_code == 200, url
        assert "k-e-y" not in answer.content.decode(), url


def test_a_key_left_empty_is_kept_unless_the_address_changes(client, sms, admin_a):
    client.force_login(admin_a)
    url = reverse("notifications:gateway", args=["sms"])
    data = {
        "provider": "web",
        "url": "https://sms.example.com/send",
        "sender": "A",
        "fields": "to={to}\ntext={text}",
        "country_code": "880",
        "is_active": "on",
        "good_answer": "ok",
    }
    assert client.post(url, data).status_code == 302
    sms.refresh_from_db()
    assert sms.secret == "k-e-y" and sms.sender == "A"
    assert client.post(url, {**data, "url": "https://evil.example.net/"}).status_code == 400
    sms.refresh_from_db()
    assert "evil" not in sms.url


def test_wrong_words_in_a_template_are_refused(client, admin_a, tenant_a):
    client.force_login(admin_a)
    url = reverse("notifications:wording_edit", args=["birthday", "sms"])
    answer = client.post(url, {"body": "{patient} {doctor}", "is_active": "on"})
    assert "{doctor}" in answer.content.decode() and answer.status_code == 400
    with tenant_context(tenant_a):
        assert not MessageTemplate.objects.exists()


@pytest.mark.parametrize("name", ["gateways", "wording"])
def test_reception_sees_messages_and_not_the_gateways(signed_in_as, name):  # noqa: F811
    client = signed_in_as("Receptionist")
    assert client.get(reverse("notifications:messages")).status_code == 200
    assert client.get(reverse(f"notifications:{name}")).status_code == 403
