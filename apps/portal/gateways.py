"""The two payment companies, behind one shape.

`start` says where to send the patient. `check` asks the company, from our server, what became
of it. Nothing the browser brings back is believed: the address somebody returns to is one they
can type.
"""

from base64 import b64encode
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from django.utils.translation import gettext_lazy as _

from apps.notifications import wire

from .models import PayBy


class PaymentError(Exception):
    pass


@dataclass
class Found:
    """What the company says. `paid` is None while it does not know yet."""

    paid: bool | None
    amount: Decimal = Decimal(0)
    currency: str = ""
    reference: str = ""
    held: bool = False
    error: str = ""


def _ask(method, url, **kwargs):
    try:
        return wire.request(method, url, **kwargs)
    except wire.WireError as exc:
        raise PaymentError(_("The payment company did not answer. Try again in a moment.")) from exc


def _their_page(url, domain):
    """Their answer says where to send the patient. It has to be a page of theirs."""
    parts = urlsplit(url or "")
    host = parts.hostname or ""
    if parts.scheme != "https" or not (host == domain or host.endswith(f".{domain}")):
        raise PaymentError(_("The payment company gave no page to pay on."))
    return url


def _number(value):
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError):
        return Decimal(0)


class SslCommerz:
    def __init__(self, setting, live):
        self.setting = setting
        self.base = f"https://{'securepay' if live else 'sandbox'}.sslcommerz.com"
        self.keys = {"store_id": setting.pay_account, "store_passwd": setting.pay_secret}

    def start(self, payment, back):
        patient = payment.patient
        answer = _ask(
            "POST",
            f"{self.base}/gwprocess/v4/api.php",
            fields={
                **self.keys,
                "total_amount": f"{payment.amount:.2f}",
                "currency": payment.currency,
                "tran_id": payment.reference.hex,
                "success_url": back,
                "fail_url": back,
                "cancel_url": back,
                "ipn_url": f"{back}?ipn=1",
                "cus_name": payment.account.full_name,
                "cus_email": payment.account.email or "none@example.com",
                "cus_add1": patient.address or "-",
                "cus_city": patient.city or "-",
                "cus_country": patient.country or "Bangladesh",
                "cus_phone": payment.account.phone or patient.phone or "-",
                "shipping_method": "NO",
                "num_of_item": "1",
                # The bill's number and nothing about what it is for.
                "product_name": payment.bill.number,
                "product_category": "Bill",
                "product_profile": "general",
            },
        ).json()
        if answer.get("status") != "SUCCESS":
            raise PaymentError(str(answer.get("failedreason") or _("The payment company refused it."))[:250])
        return _their_page(answer.get("GatewayPageURL"), "sslcommerz.com"), str(
            answer.get("sessionkey") or ""
        )

    def check(self, payment):
        answer = _ask(
            "GET",
            f"{self.base}/validator/api/merchantTransIDvalidationAPI.php",
            fields={**self.keys, "tran_id": payment.reference.hex, "format": "json"},
        ).json()
        if answer.get("APIConnect") != "DONE":
            raise PaymentError(_("The payment company did not say what became of it."))
        rows = [row for row in answer.get("element") or [] if isinstance(row, dict)]
        good = next((row for row in rows if row.get("status") in ("VALID", "VALIDATED")), None)
        if good is None:
            over = any(row.get("status") in ("FAILED", "CANCELLED", "EXPIRED") for row in rows)
            return Found(False if over else None, error=str(rows[0].get("error") or "")[:250] if rows else "")
        return Found(
            True,
            _number(good.get("amount")),
            str(good.get("currency_type") or good.get("currency") or ""),
            str(good.get("bank_tran_id") or good.get("val_id") or ""),
            held=str(good.get("risk_level", "0")) == "1",
        )


#: Money these currencies have no hundredths of.
WHOLE = {"JPY", "KRW", "VND", "CLP", "XAF", "XOF", "UGX"}


class Stripe:
    base = "https://api.stripe.com/v1/checkout/sessions"

    def __init__(self, setting, live):
        key = b64encode(f"{setting.pay_secret}:".encode()).decode()
        self.headers = {"Authorization": f"Basic {key}"}

    @staticmethod
    def units(amount, currency):
        return int(amount if currency in WHOLE else amount * 100)

    def start(self, payment, back):
        answer = _ask(
            "POST",
            self.base,
            headers={**self.headers, "Idempotency-Key": payment.reference.hex},
            fields={
                "mode": "payment",
                "success_url": back,
                "cancel_url": back,
                "client_reference_id": payment.reference.hex,
                "line_items[0][quantity]": "1",
                "line_items[0][price_data][currency]": payment.currency.lower(),
                "line_items[0][price_data][unit_amount]": str(self.units(payment.amount, payment.currency)),
                "line_items[0][price_data][product_data][name]": payment.bill.number,
            },
        )
        found = answer.json()
        if not answer.ok:
            raise PaymentError(str((found.get("error") or {}).get("message") or _("Refused."))[:250])
        return _their_page(found.get("url"), "stripe.com"), str(found.get("id") or "")

    def check(self, payment):
        if not payment.session_ref:
            return Found(None)
        answer = _ask("GET", f"{self.base}/{payment.session_ref}", headers=self.headers)
        found = answer.json()
        if not answer.ok:
            raise PaymentError(_("The payment company did not say what became of it."))
        if found.get("client_reference_id") != payment.reference.hex:
            return Found(True, held=True, error=str(_("It belongs to another payment.")))
        if found.get("payment_status") != "paid":
            return Found(False if found.get("status") == "expired" else None)
        currency = str(found.get("currency") or "").upper()
        amount = _number(found.get("amount_total"))
        return Found(
            True,
            amount if currency in WHOLE else amount / 100,
            currency,
            str(found.get("payment_intent") or ""),
        )


def gateway_for(setting, pay_by=None, live=None):
    kind = pay_by or setting.pay_by
    live = setting.pay_live if live is None else live
    return (Stripe if kind == PayBy.STRIPE else SslCommerz)(setting, live)
