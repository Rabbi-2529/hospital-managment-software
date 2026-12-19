"""Putting one message on one wire."""

import re
from base64 import b64encode
from email.utils import formataddr

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.utils.translation import gettext_lazy as _

from apps.branding.services import get_site_identity

from . import wire
from .models import Channel, Gateway, Provider
from .wording import fill


class SendError(Exception):
    """It did not go. `again` says whether there is any point in trying later."""

    def __init__(self, message, again=False):
        super().__init__(str(message))
        self.again = again


def gateway_for(channel):
    return Gateway.objects.filter(channel=channel, is_active=True).first()


def platform_mail_works():
    """Without a server the mail backend only ever raises."""
    return not settings.EMAIL_BACKEND.endswith("smtp.EmailBackend") or bool(settings.EMAIL_HOST)


def can_send(channel):
    if channel == Channel.EMAIL and platform_mail_works():
        return True
    return Gateway.objects.filter(channel=channel, is_active=True).exists()


def international(phone, country_code="880"):
    """`01712-345678` and `+880 1712 345678` are the same telephone."""
    digits = re.sub(r"\D", "", phone or "")
    if (phone or "").strip().startswith("+"):
        return digits
    if digits.startswith("00"):
        return digits[2:]
    if digits.startswith("0"):
        return country_code + digits[1:]
    return digits if digits.startswith(country_code) else country_code + digits


def _reason(answer, gateway):
    """What the gateway said, without the key it may have repeated back."""
    said = re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", answer.text)).strip()
    if gateway.secret:
        said = said.replace(gateway.secret, "***")
    return f"{answer.status}: {said}"[:250]


def _ask(method, url, **kwargs):
    try:
        return wire.request(method, url, **kwargs)
    except wire.WireError as exc:
        if exc.maybe:
            # Sending it twice is worse than not being sure: they would get two texts.
            raise SendError(_("The gateway did not answer. It may have arrived.")) from exc
        raise SendError(exc, again=True) from exc


def _by_web(gateway, to, text):
    values = {
        "to": international(to, gateway.country_code),
        "text": text,
        "sender": gateway.sender,
        "account": gateway.account,
        "secret": gateway.secret,
    }
    fields = {}
    for line in gateway.fields.splitlines():
        name, found, value = line.partition("=")
        if found and name.strip():
            # The text goes in whole: `fill` would close up the spaces a patient's name has.
            fields[name.strip()] = text if value.strip() == "{text}" else fill(value.strip(), values)
    answer = _ask("POST", gateway.url, fields=fields)
    worked = answer.ok and (not gateway.good_answer or gateway.good_answer.lower() in answer.text.lower())
    if not worked:
        raise SendError(_reason(answer, gateway), again=answer.status in (429, 500, 502, 503, 504))
    return ""


def _by_twilio(gateway, to, text):
    number = f"+{international(to, gateway.country_code)}"
    sender, fields = gateway.sender.strip(), {"Body": text}
    if gateway.channel == Channel.WHATSAPP:
        fields |= {"To": f"whatsapp:{number}", "From": f"whatsapp:{sender.removeprefix('whatsapp:')}"}
    elif sender.startswith("MG"):
        fields |= {"To": number, "MessagingServiceSid": sender}
    else:
        fields |= {"To": number, "From": sender}
    key = b64encode(f"{gateway.account}:{gateway.secret}".encode()).decode()
    answer = _ask(
        "POST",
        f"https://api.twilio.com/2010-04-01/Accounts/{gateway.account}/Messages.json",
        fields=fields,
        headers={"Authorization": f"Basic {key}"},
    )
    if not answer.ok:
        raise SendError(
            answer.json().get("message") or _reason(answer, gateway),
            again=answer.status in (429, 500, 502, 503, 504),
        )
    return answer.json().get("sid") or ""


def send_email(tenant, to, subject, body, attachments=(), gateway=None):
    """From the hospital's own mail server if it has one, or ours in the hospital's name."""
    gateway = gateway or gateway_for(Channel.EMAIL)
    site = get_site_identity(tenant)
    connection, sender = None, settings.DEFAULT_FROM_EMAIL
    if gateway is not None:
        port = gateway.port or 587
        try:
            wire.public_address(gateway.host, port)
        except wire.WireError as exc:
            raise SendError(exc) from exc
        connection = get_connection(
            "django.core.mail.backends.smtp.EmailBackend",
            host=gateway.host,
            port=port,
            username=gateway.account,
            password=gateway.secret,
            use_ssl=port == 465,
            use_tls=port != 465,
            timeout=wire.TIMEOUT,
        )
        sender = gateway.sender or gateway.account
    elif not platform_mail_works():
        raise SendError(_("No mail server is set up."))
    name = re.sub(r"[\r\n]+", " ", site.site_name if site else tenant.name)
    mail = EmailMessage(
        subject=re.sub(r"\s+", " ", subject).strip(),
        body=body,
        from_email=formataddr((name, sender)),
        to=[to] if isinstance(to, str) else list(to),
        reply_to=[site.email] if site and site.email else None,
        connection=connection,
        attachments=list(attachments),
    )
    try:
        mail.send(fail_silently=False)
    except Exception as exc:
        said = str(exc)
        if gateway is not None and gateway.secret:
            said = said.replace(gateway.secret, "***")
        raise SendError(said[:250], again=isinstance(exc, OSError)) from exc
    return ""


def send(message, text=None, gateway=None):
    """Send it, or raise `SendError`. Returns the gateway's own number for it."""
    text = message.body if text is None else text
    if message.channel == Channel.EMAIL:
        return send_email(message.tenant, message.to, message.subject, text, gateway=gateway)
    gateway = gateway or gateway_for(message.channel)
    if gateway is None:
        raise SendError(_("No gateway is set up for it."))
    return (_by_twilio if gateway.provider == Provider.TWILIO else _by_web)(gateway, message.to, text)
