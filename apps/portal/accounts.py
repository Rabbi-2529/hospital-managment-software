"""Making an account, signing in, and coming to see somebody's records.

Two separate questions, and they are never taken for one another:

* Is this telephone theirs? A code sent to it answers that.
* Are these records theirs? The telephone alone does not. In many families one number is
  written on everybody's file, so a number that matches still has to come with the patient
  number and date of birth of the person in question. Failing that, the desk gives a code to
  somebody whose papers it has seen.
"""

import secrets
import uuid
from datetime import date, timedelta

from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext_lazy as _

from apps.core.tenancy import require_current_tenant
from apps.core.throttle import allow
from apps.masters.models import Branch
from apps.notifications import outbox
from apps.notifications.channels import can_send, gateway_for, international
from apps.notifications.models import Channel, MessageState
from apps.patients.services import find_duplicates, register_patient, resolve_mrn

from .models import (
    CodePurpose,
    PortalAccount,
    PortalCode,
    PortalInvite,
    PortalLink,
    PortalSetting,
    Relation,
)

WRONG_TRIES, LOCKED_FOR = 8, timedelta(minutes=15)
CODE_LIFE, CODE_TRIES = timedelta(minutes=10), 5
INVITE_LIFE = timedelta(days=7)
GROWN_UP = 18
#: No 0, O, 1, I or L: this is read out over a counter.
LETTERS = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
#: Checked against when there is no such account, so that takes as long as a wrong password.
NOBODY = None


class PortalError(ValidationError):
    pass


def settings():
    """This hospital's, or a closed one nobody has saved yet."""
    return PortalSetting.objects.first() or PortalSetting(tenant=require_current_tenant())


def _hash(value, salt):
    return salted_hmac(f"apps.portal.{salt}", value, algorithm="sha256").hexdigest()


def _country_code():
    gateway = gateway_for(Channel.SMS)
    return gateway.country_code if gateway else "880"


def read_contact(text):
    """(phone, email) from the one box they type either into."""
    text = (text or "").strip()
    if "@" in text:
        email = text.lower()
        validate_email(email)
        return "", email
    phone = international(text, _country_code())
    if not 8 <= len(phone) <= 15:
        raise PortalError(_("Enter a telephone number or an email address."))
    return phone, ""


def _with_contact(phone, email):
    return PortalAccount.objects.filter(**({"phone": phone} if phone else {"email": email})).first()


def check_new_password(password, name="", contact=""):
    stranger = PortalAccount(full_name=name, email=contact if "@" in contact else "", phone="")
    validate_password(password, stranger)


# ---------------------------------------------------------------------- codes


def _send_code(code_row):
    """Make a code, send it, and say whether it went."""
    code = f"{secrets.randbelow(10**6):06d}"
    code_row.code_hash = _hash(f"{code_row.token}:{code}", "code")
    code_row.expires_at = timezone.now() + CODE_LIFE
    code_row.save()
    channel = Channel.SMS if code_row.phone else Channel.EMAIL
    sent = outbox.send_code(channel=channel, to=code_row.phone or code_row.email, code=code)
    return sent.state == MessageState.SENT


def _ask_for_code(contact, purpose, address):
    """The limits that keep this from being used to send a thousand texts to somebody."""
    phone, email = read_contact(contact)
    channel = Channel.SMS if phone else Channel.EMAIL
    if not can_send(channel):
        raise PortalError(
            _("We cannot send text messages yet. Use an email address.")
            if phone
            else _("We cannot send email yet. Use a telephone number.")
        )
    tenant = require_current_tenant().pk
    if not (
        allow(f"code-to:{tenant}:{phone or email}", times=3, seconds=900)
        and allow(f"code-from:{tenant}:{address}", times=20, seconds=3600)
        and allow(f"codes:{tenant}", times=300, seconds=3600)
    ):
        raise PortalError(_("Too many codes were asked for. Wait a quarter of an hour."))
    return phone, email


def ask_to_join(*, full_name, contact, password, address):
    """Begin an account. Returns the token of the code to type next.

    Says the same whether or not there is an account already: a stranger must not be able to
    find out who is a patient here by trying numbers.
    """
    check_new_password(password, full_name, contact)
    phone, email = _ask_for_code(contact, CodePurpose.JOIN, address)
    row = PortalCode(
        tenant=require_current_tenant(),
        purpose=CodePurpose.JOIN,
        phone=phone,
        email=email,
        full_name=full_name.strip()[:150],
        password=make_password(password),
    )
    if _with_contact(phone, email) is not None:
        return uuid.uuid4()
    if not _send_code(row):
        raise PortalError(_("The code could not be sent. Check the number, or try again later."))
    return row.token


def ask_to_reset(*, contact, address):
    phone, email = _ask_for_code(contact, CodePurpose.RESET, address)
    account = _with_contact(phone, email)
    if account is None or not account.is_active:
        return uuid.uuid4()
    row = PortalCode(tenant=require_current_tenant(), purpose=CodePurpose.RESET, phone=phone, email=email)
    _send_code(row)
    return row.token


WRONG_CODE = _("That code is wrong, or too old. Ask for a new one.")


def _use_code(token, code, purpose):
    with transaction.atomic():
        row = (
            PortalCode.objects.select_for_update(of=("self",))
            .filter(token=token, purpose=purpose, used_at__isnull=True, expires_at__gt=timezone.now())
            .first()
        )
        if row is None or row.tries >= CODE_TRIES:
            return None
        row.tries += 1
        good = constant_time_compare(_hash(f"{row.token}:{(code or '').strip()}", "code"), row.code_hash)
        if good:
            row.used_at = timezone.now()
        # Saved and committed whether or not it was right, or the tries would not add up.
        row.save(update_fields=["tries", "used_at", "updated_at"])
        return row if good else None


def join(token, code):
    row = _use_code(token, code, CodePurpose.JOIN)
    if row is None:
        raise PortalError(WRONG_CODE)
    account = PortalAccount(
        tenant=row.tenant, full_name=row.full_name, phone=row.phone, email=row.email, password=row.password
    )
    try:
        with transaction.atomic():
            account.save()
    except IntegrityError:
        raise PortalError(_("There is an account with that already. Sign in.")) from None
    PortalCode.objects.filter(pk=row.pk).update(password="")
    return account


def reset_password(token, code, password):
    check_new_password(password)
    row = _use_code(token, code, CodePurpose.RESET)
    account = _with_contact(row.phone, row.email) if row else None
    if account is None or not account.is_active:
        raise PortalError(WRONG_CODE)
    change_password(account, password)
    return account


def change_password(account, password):
    check_new_password(password, account.full_name, account.email)
    account.set_password(password)
    account.wrong_tries, account.locked_until = 0, None
    account.save(update_fields=["password", "wrong_tries", "locked_until", "updated_at"])


# ------------------------------------------------------------------ signing in

WRONG = _("That does not match an account here.")
TOO_MANY = _("Too many wrong passwords. Wait a quarter of an hour, or ask for a new password.")


def sign_in(*, contact, password, address):
    """The account, or an error that does not say which half was wrong."""
    global NOBODY
    tenant = require_current_tenant().pk
    if not allow(f"portal-in:{tenant}:{address}", times=60, seconds=900):
        raise PortalError(_("Too many tries. Wait a quarter of an hour."))
    try:
        phone, email = read_contact(contact)
    except ValidationError:
        raise PortalError(WRONG) from None
    account = _with_contact(phone, email)
    if account is None:
        NOBODY = NOBODY or make_password(secrets.token_hex(16))
        check_password(password, NOBODY)
        # Locked out just the same, or being locked out would say that there is an account.
        known = allow(f"portal-nobody:{tenant}:{phone or email}", times=WRONG_TRIES, seconds=900)
        raise PortalError(WRONG if known else TOO_MANY)
    if account.is_locked:
        raise PortalError(TOO_MANY)
    if not account.check_password(password):
        account.wrong_tries += 1
        if account.wrong_tries >= WRONG_TRIES:
            account.wrong_tries, account.locked_until = 0, timezone.now() + LOCKED_FOR
        account.save(update_fields=["wrong_tries", "locked_until", "updated_at"])
        raise PortalError(WRONG)
    if not account.is_active:
        raise PortalError(_("This account has been stopped. Ring the hospital."))
    account.wrong_tries, account.locked_until, account.last_seen = 0, None, timezone.now()
    account.save(update_fields=["wrong_tries", "locked_until", "last_seen", "updated_at"])
    return account


# ------------------------------------------------------------- whose records


def eighteenth(born):
    try:
        return born.replace(year=born.year + GROWN_UP)
    except ValueError:  # 29 February
        return date(born.year + GROWN_UP, 3, 1)


def give_access(account, patient, relation, *, actor=None):
    """Let this account see this patient."""
    if patient.is_merged or patient.is_deleted:
        raise PortalError(_("That record is no longer used."))
    until = None
    if relation == Relation.CHILD:
        if patient.date_of_birth is None:
            raise PortalError(_("Their date of birth has to be on their record first."))
        until = eighteenth(patient.date_of_birth)
        if until <= timezone.localdate():
            raise PortalError(_("They are grown up, so they need an account of their own."))
    if relation == Relation.SELF:
        other = account.links.standing().filter(relation=Relation.SELF).exclude(patient=patient).first()
        if other is not None:
            raise PortalError(_("This account already has a record of its own."))
    link, _made = PortalLink.objects.update_or_create(
        tenant=account.tenant,
        account=account,
        patient=patient,
        defaults={"relation": relation, "until": until, "added_by": actor},
    )
    return link


NOT_FOUND = _(
    "We could not match that. Check the patient number and date of birth. If your telephone number has "
    "changed, the front desk can give you a code instead."
)


def _is_theirs(account, patient):
    """The contact they have proved is the one written on that record."""
    code = _country_code()
    phones = {international(number, code) for number in (patient.phone, patient.alt_phone) if number}
    by_phone = account.phone and account.phone in phones
    by_email = account.email and patient.email and account.email == patient.email.lower()
    return bool(by_phone or by_email)


def _few_tries(account):
    if not allow(f"portal-claim:{account.pk}", times=6, seconds=24 * 3600):
        raise PortalError(_("That is enough tries for today. The front desk can give you a code."))


def claim(account, *, mrn, date_of_birth, relation):
    """Somebody who has been here before, from what is printed on their patient card."""
    if relation not in (Relation.SELF, Relation.CHILD):
        raise PortalError(_("For another grown up, ask the front desk for a code."))
    _few_tries(account)
    patient = resolve_mrn(account.tenant, mrn)
    good = (
        patient is not None
        and not patient.is_deleted
        and not patient.is_deceased
        and not patient.dob_is_estimated
        and patient.date_of_birth == date_of_birth
        and _is_theirs(account, patient)
    )
    if not good:
        raise PortalError(NOT_FOUND)
    return give_access(account, patient, relation)


@transaction.atomic
def register(account, *, full_name, gender, date_of_birth, relation):
    """Somebody who has never been here."""
    if relation not in (Relation.SELF, Relation.CHILD):
        raise PortalError(_("For another grown up, ask the front desk for a code."))
    if date_of_birth > timezone.localdate():
        raise PortalError(_("That date of birth has not come yet."))
    if relation == Relation.CHILD and eighteenth(date_of_birth) <= timezone.localdate():
        raise PortalError(_("They are grown up, so they need an account of their own."))
    if not allow(f"portal-new:{account.pk}", times=6, seconds=24 * 3600):
        raise PortalError(_("That is enough for today. The front desk can add the others."))
    if relation == Relation.SELF and account.links.standing().filter(relation=Relation.SELF).exists():
        raise PortalError(_("This account already has a record of its own."))
    phone = f"+{account.phone}" if account.phone else ""
    same = find_duplicates(tenant=account.tenant, full_name=full_name, date_of_birth=date_of_birth)
    if any(match.confidence == "certain" for match in same):
        # Said without saying whose it is. They still have to show that it is theirs.
        raise PortalError(
            _("There may already be a record for this person. Use their patient number, or ask the desk.")
        )
    branch = Branch.objects.usable().first()
    if branch is None:
        raise PortalError(_("The hospital is not ready for this yet."))
    patient = register_patient(
        tenant=account.tenant,
        branch=branch,
        full_name=full_name.strip(),
        gender=gender,
        date_of_birth=date_of_birth,
        phone=phone,
        email=account.email,
        guardian_name=account.full_name if relation == Relation.CHILD else "",
    )
    return give_access(account, patient, relation)


# ------------------------------------------------------------ codes at the desk


def invite(patient, relation, *, actor):
    """A code to write down for somebody standing at the desk. Shown once, and not kept."""
    if patient.is_merged or patient.is_deleted:
        raise PortalError(_("That record is no longer used."))
    if relation == Relation.CHILD:
        if patient.date_of_birth is None:
            raise PortalError(_("Their date of birth has to be on their record first."))
        if eighteenth(patient.date_of_birth) <= timezone.localdate():
            raise PortalError(_("They are grown up, so they need an account of their own."))
    code = "".join(secrets.choice(LETTERS) for _n in range(8))
    # The last one given out stops working, so a lost slip is dealt with by making another.
    patient.portal_invites.filter(used_at__isnull=True, relation=relation).delete()
    PortalInvite.objects.create(
        tenant=patient.tenant,
        patient=patient,
        relation=relation,
        code_hash=_hash(f"{patient.tenant_id}:{code}", "invite"),
        expires_at=timezone.now() + INVITE_LIFE,
        made_by=actor,
    )
    return f"{code[:4]}-{code[4:]}"


def _invite_row(tenant_id, code):
    plain = "".join(letter for letter in (code or "").upper() if letter.isalnum())
    row = (
        PortalInvite.objects.select_for_update(of=("self",))
        .select_related("patient", "made_by")
        .filter(code_hash=_hash(f"{tenant_id}:{plain}", "invite"))
        .first()
    )
    if row is None or not row.is_open:
        raise PortalError(_("That code is wrong, used already, or more than a week old."))
    return row


@transaction.atomic
def check_invite(code, *, address):
    """Somebody with a code from the desk may make an account. It is not used up by that."""
    tenant = require_current_tenant().pk
    if not allow(f"portal-invited:{tenant}:{address}", times=10, seconds=3600):
        raise PortalError(_("Too many tries. Wait an hour."))
    _invite_row(tenant, code)


@transaction.atomic
def use_invite(account, code):
    if not allow(f"portal-invite:{account.pk}", times=10, seconds=3600):
        raise PortalError(_("Too many tries. Wait an hour."))
    row = _invite_row(account.tenant_id, code)
    link = give_access(account, row.patient, row.relation, actor=row.made_by)
    row.used_at, row.used_by = timezone.now(), account
    row.save(update_fields=["used_at", "used_by", "updated_at"])
    return link
