"""The REST API: whose key it is, what it may do, and what other systems are told."""

import hashlib
import hmac
import json
from datetime import datetime, timedelta
from decimal import Decimal as D

from django.conf import settings as django_settings
from django.db import connection, transaction
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

import jwt
import pytest

from apps.accounts.models import LoginActivity
from apps.api import hooks, keys
from apps.api.events import EVENTS
from apps.api.models import ApiKey, ApiSession, Delivery, DeliveryState, Webhook
from apps.api.scopes import SCOPES
from apps.api.urls import router
from apps.appointments.models import Appointment
from apps.billing import ledger
from apps.core.tenancy import tenant_context
from apps.emr import services as notes
from apps.emr.models import Consultation, ConsultationStatus, Prescription, Vitals
from apps.inventory.models import Item, ItemCategory, ItemLevel, Storeroom
from apps.lab.models import LabOrder
from apps.masters.models import Department
from apps.notifications import wire
from apps.notifications.models import Notice
from apps.patients.models import ChronicCondition, Patient, PatientAllergy
from apps.staff.models import Availability, Doctor

from .test_billing import desk  # noqa: F401
from .test_ipd import (  # noqa: F401
    admit,
    doctor,
    make_patient,
    patient,
    signed_in_as,
    stay,
    wards,
)
from .test_pharmacy import shop  # noqa: F401

pytestmark = pytest.mark.django_db
LISTS = [prefix for prefix, _viewset, _basename in router.registry]


class Caller:
    """Another system, with a key or a token and no cookies."""

    def __init__(self, secret=""):
        self.client = Client()
        self.headers = {"authorization": f"Bearer {secret}"} if secret else {}

    def get(self, path, **params):
        return self.client.get(f"/api/v1/{path}", params, headers=self.headers)

    def post(self, path, **data):
        return self.client.post(
            f"/api/v1/{path}", data, content_type="application/json", headers=self.headers
        )

    def patch(self, path, **data):
        return self.client.patch(
            f"/api/v1/{path}", data, content_type="application/json", headers=self.headers
        )


def switch_on(tenant):
    tenant.feature_overrides = {"api": True}
    tenant.save()


@pytest.fixture
def counting(settings):
    from django.core.cache import cache

    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def alpha(tenant_a, branch_a, admin_a):
    """A key to everything at hospital A."""
    switch_on(tenant_a)
    _row, secret = keys.make_key(tenant=tenant_a, name="Everything", scopes=list(SCOPES), actor=admin_a)
    return Caller(secret)


@pytest.fixture
def beta(tenant_b, branch_b, admin_b):
    switch_on(tenant_b)
    _row, secret = keys.make_key(tenant=tenant_b, name="Everything", scopes=list(SCOPES), actor=admin_b)
    return Caller(secret)


def limited(tenant, actor, *scopes, **extra):
    _row, secret = keys.make_key(tenant=tenant, name="Some", scopes=list(scopes), actor=actor, **extra)
    return Caller(secret)


def clinic(tenant, branch, doctor):  # noqa: F811
    """Open every day, so that a test does not depend on which day it is run."""
    with tenant_context(tenant):
        for weekday in range(7):
            Availability.objects.create(
                tenant=tenant,
                doctor=doctor,
                branch=branch,
                weekday=weekday,
                starts_at="09:00",
                ends_at="12:00",
            )


def tomorrow(hour=9, minute=0):
    day = timezone.localdate() + timedelta(days=1)
    return timezone.make_aware(datetime(day.year, day.month, day.day, hour, minute))


@pytest.fixture
def everything(tenant_a, branch_a, admin_a, desk, shop, stay, doctor, patient):  # noqa: F811
    """At least one of each thing the API lists, all at hospital A."""
    clinic(tenant_a, branch_a, doctor)
    with tenant_context(tenant_a):
        Department.objects.create(tenant=tenant_a, branch=branch_a, name="Medicine X", code="MEDX")
        desk.visit("500")
        note = Consultation.objects.create(
            tenant=tenant_a,
            patient=patient,
            doctor=doctor,
            branch=branch_a,
            chief_complaint="Fever",
            status=ConsultationStatus.SIGNED,
            signed_at=timezone.now(),
        )
        Prescription.objects.create(tenant=tenant_a, consultation=note, patient=patient, doctor=doctor)
        Vitals.objects.create(tenant=tenant_a, patient=patient, pulse=80)
        PatientAllergy.objects.create(tenant=tenant_a, patient=patient, substance="Penicillin")
        ChronicCondition.objects.create(tenant=tenant_a, patient=patient, name="Asthma")
        desk.test("600")
        desk.pay(desk.bill("1000"), "400")
        shop.fill(shop.napa, 50)
        category = ItemCategory.objects.create(tenant=tenant_a, name="Linen X", code="LNX")
        item = Item.objects.create(tenant=tenant_a, category=category, name="Bed sheet", code="BS1")
        store = Storeroom.objects.filter(branch=branch_a).first() or Storeroom.objects.create(
            tenant=tenant_a, branch=branch_a, name="Central", code="CS1"
        )
        ItemLevel.objects.create(tenant=tenant_a, store=store, item=item, quantity=12)
    return desk


# ------------------------------------------------------------------- whose key it is


def test_a_key_is_shown_once_and_only_its_digest_is_kept(tenant_a, alpha, admin_a):
    row, secret = keys.make_key(tenant=tenant_a, name="Site", scopes=["patients:read"], actor=admin_a)
    kept = ApiKey._base_manager.filter(pk=row.pk).values().get()
    assert secret not in str(kept) and kept["digest"] == hashlib.sha256(secret.encode()).hexdigest()
    assert Caller(secret).get("me/").json() == {
        "kind": "key",
        "name": "Site",
        "email": None,
        "hospital": tenant_a.name,
        "hospital_slug": "alpha",
        "read_only": False,
        "scopes": ["patients:read"],
    }


def test_nobody_gets_in_without_a_good_key(alpha, tenant_a, tenant_b, admin_a, client):
    good = alpha.headers["authorization"].removeprefix("Bearer ")
    _hms, _number, rest = good.split("_", 2)
    for bad in (
        "",
        "x",
        good[:-1],
        f"hms_{tenant_b.pk}_{rest}",
        f"hms_999999_{rest}",
        "hms__",
        "hms_²_x",
        "é",
    ):
        answer = Caller(bad).get("patients/")
        assert answer.status_code == 401, bad
        assert answer["WWW-Authenticate"].startswith("Bearer")
        assert answer.json()["error"]["code"] in ("not_authenticated", "authentication_failed")
    # Being signed in to the website is not being let in here: no cookie does that.
    client.force_login(admin_a)
    assert client.get("/api/v1/patients/").status_code == 401


def test_a_key_stops_when_it_is_switched_off_or_out_of_date(tenant_a, alpha, admin_a):
    today = timezone.localdate()
    caller = limited(tenant_a, admin_a, "patients:read", expires_on=today)
    assert caller.get("patients/").status_code == 200
    ApiKey._base_manager.filter(name="Some").update(expires_on=today - timedelta(days=1))
    assert caller.get("patients/").status_code == 401
    ApiKey._base_manager.filter(name="Some").update(expires_on=None)
    with tenant_context(tenant_a):
        keys.switch_off(ApiKey.objects.get(name="Some"), actor=admin_a)
    assert caller.get("patients/").status_code == 401


def test_nobody_puts_on_a_key_what_they_may_not_do(tenant_a, user_a, grant):
    from django.core.exceptions import ValidationError

    grant(user_a, "patients.view_patient")
    for scopes in (["billing:read"], ["patients:write"], ["patients:read", "lab:read"], ["no:such"], []):
        with pytest.raises(ValidationError):
            keys.make_key(tenant=tenant_a, name="Too much", scopes=scopes, actor=user_a)
    assert keys.make_key(tenant=tenant_a, name="Fine", scopes=["patients:read"], actor=user_a)


# ----------------------------------------------------------------- one hospital only


def first_ids(caller):
    found = {}
    for name in LISTS:
        answer = caller.get(f"{name}/")
        assert answer.status_code == 200, (name, answer.content)
        found[name] = [row["id"] for row in answer.json()["results"]]
    return found


def test_no_list_shows_one_hospital_anothers_records(everything, alpha, beta):
    ours, theirs = first_ids(alpha), first_ids(beta)
    assert [name for name, ids in ours.items() if not ids] == [], "a list with nothing on it proves nothing"
    for name, ids in ours.items():
        assert not set(ids) & set(theirs[name]), name
        for pk in ids:
            assert alpha.get(f"{name}/{pk}/").status_code == 200, (name, pk)
            assert beta.get(f"{name}/{pk}/").status_code == 404, (name, pk)
    who, when = ours["patients"][0], ours["appointments"][0]
    for path in (f"patients/{who}/allergies/", f"patients/{who}/conditions/"):
        assert len(alpha.get(path).json()) == 1
        assert beta.get(path).status_code == 404
    assert beta.get(f"doctors/{ours['doctors'][0]}/slots/").status_code == 404
    assert beta.patch(f"patients/{who}/", full_name="Not Yours").status_code == 404
    assert beta.post(f"appointments/{when}/cancel/").status_code == 404
    assert beta.post(f"appointments/{when}/reschedule/", start_at=tomorrow()).status_code == 404
    # Asking for somebody else's number in a filter finds nothing, and is not an error.
    assert beta.get("appointments/", patient=who).json()["count"] == 0


def test_the_key_decides_and_not_who_is_signed_in_to_the_website(everything, beta, admin_a):
    """A browser signed in to hospital A, sending hospital B's key."""
    beta.client.force_login(admin_a)
    assert beta.get("me/").json()["hospital_slug"] == "beta"
    assert beta.get("patients/").json()["count"] == 0


def test_nothing_of_another_hospital_can_be_linked_to(
    alpha, tenant_b, branch_b, tenant_a, branch_a, doctor  # noqa: F811
):
    clinic(tenant_a, branch_a, doctor)
    stranger = make_patient(tenant_b, branch_b, name="Somebody Else")
    answer = alpha.post("appointments/", patient=stranger.pk, doctor=doctor.pk, start_at=tomorrow())
    assert (answer.status_code, list(answer.json()["error"]["fields"])) == (400, ["patient"])
    answer = alpha.post(
        "patients/", full_name="New Person", gender="male", date_of_birth="1990-01-01", branch=branch_b.pk
    )
    assert (answer.status_code, list(answer.json()["error"]["fields"])) == (400, ["branch"])


# ----------------------------------------------------------------------- what it may


def actions():
    for prefix, viewset, _basename in router.registry:
        named = {"list", "retrieve"} | {action.__name__ for action in viewset.get_extra_actions()}
        named |= {name for name in ("create", "partial_update", "destroy") if hasattr(viewset, name)}
        for name in named:
            yield prefix, viewset, name


def test_every_action_says_who_may_do_it():
    """One that does not would be closed, and this says so before a customer does."""
    known = {permission for scope in SCOPES.values() for permission in scope.permissions}
    for prefix, viewset, name in actions():
        assert viewset.perms.get(name), f"{prefix}.{name} names no permission"
        assert viewset.perms[name] in known, f"no key can be given {prefix}.{name}"


def test_a_scope_opens_what_it_says_and_nothing_else(everything, tenant_a, admin_a, alpha):
    opens = {
        "directory:read": {"branches", "departments", "services", "doctors"},
        "patients:read": {"patients"},
        "patients:write": {"patients"},
        "appointments:read": {"appointments", "doctors"},
        "appointments:write": {"appointments", "doctors"},
        "records:read": {"consultations", "prescriptions", "vitals", "admissions"},
        "lab:read": {"lab-orders", "lab-tests"},
        "billing:read": {"bills", "receipts"},
        "stock:read": {"items", "item-stock", "medicines", "medicine-stock"},
    }
    assert set(opens) == set(SCOPES)
    assert set().union(*opens.values()) == set(LISTS)
    for scope, lists in opens.items():
        caller = limited(tenant_a, admin_a, scope)
        for name in LISTS:
            assert caller.get(f"{name}/").status_code == (200 if name in lists else 403), (scope, name)


def test_reading_is_not_changing(tenant_a, admin_a, alpha, patient):  # noqa: F811
    caller = limited(tenant_a, admin_a, "patients:read", "appointments:read")
    answer = caller.patch(f"patients/{patient.pk}/", full_name="Changed")
    assert (answer.status_code, answer.json()["error"]["code"]) == (403, "not_allowed")
    assert caller.post("patients/", full_name="X").status_code == 403
    assert caller.post("appointments/").status_code == 403
    assert caller.get(f"patients/{patient.pk}/allergies/").status_code == 403
    assert alpha.client.delete(f"/api/v1/patients/{patient.pk}/", headers=alpha.headers).status_code == 405


def test_what_the_subscription_allows(tenant_a, alpha, patient):  # noqa: F811
    def code(answer):
        return answer.status_code, answer.json().get("error", {}).get("code")

    tenant_a.paid_until = timezone.localdate() - timedelta(days=60)
    tenant_a.save()
    assert tenant_a.is_read_only
    assert alpha.get(f"patients/{patient.pk}/").status_code == 200
    assert code(alpha.patch(f"patients/{patient.pk}/", full_name="Changed")) == (403, "read_only")
    tenant_a.lifecycle, tenant_a.suspended_reason = "suspended", "Unpaid"
    tenant_a.save()
    assert code(alpha.get("patients/")) == (403, "hospital_locked")
    tenant_a.lifecycle, tenant_a.paid_until = "active", timezone.localdate() + timedelta(days=9)
    tenant_a.feature_overrides = {}
    tenant_a.save()
    assert code(alpha.get("patients/")) == (403, "not_in_plan")


def test_so_many_calls_a_minute(counting, settings, alpha, tenant_a, admin_a, beta):
    settings.API_CALLS_PER_MINUTE, settings.API_HOSPITAL_CALLS_PER_MINUTE = 3, 5
    other = limited(tenant_a, admin_a, "patients:read")
    answers = [alpha.get("patients/") for _n in range(4)]
    if [a.status_code for a in answers] != [200, 200, 200, 429]:  # the minute turned over half way
        answers = [alpha.get("patients/") for _n in range(4)]
    assert [a.status_code for a in answers] == [200, 200, 200, 429]
    assert [a["X-RateLimit-Remaining"] for a in answers] == ["2", "1", "0", "0"]
    assert 0 < int(answers[-1]["Retry-After"]) <= 60
    assert answers[-1].json()["error"]["code"] == "throttled"
    # One greedy key uses up some of its own hospital's share, and none of anybody else's.
    assert other.get("patients/").status_code == 200
    assert other.get("patients/").status_code == 429
    assert beta.get("patients/").status_code == 200


# -------------------------------------------------------------------- staff signing in


def sign_in(email="admin@alpha.test", password="alpha-pass-123", **extra):
    return Caller().post("auth/token/", email=email, password=password, **extra)


@pytest.fixture
def pair(alpha):
    answer = sign_in(device="Ward phone")
    assert answer.status_code == 200, answer.content
    return answer.json()


def test_staff_sign_in_and_may_do_what_their_role_may(alpha, tenant_a, signed_in_as):  # noqa: F811
    signed_in_as("Cashier")
    token = sign_in("cashier@alpha.test", "role-pass-123").json()["access"]
    caller = Caller(token)
    me = caller.get("me/").json()
    assert (me["kind"], me["email"], me["scopes"]) == (
        "user",
        "cashier@alpha.test",
        ["patients:read", "billing:read"],
    )
    assert caller.get("bills/").status_code == 200
    assert caller.get("consultations/").status_code == 403
    assert LoginActivity.objects.filter(email_attempted="cashier@alpha.test", result="success").exists()


def test_a_wrong_password_is_refused_and_written_down(alpha, platform_user):
    for email in ("admin@alpha.test", "nobody@alpha.test"):
        answer = sign_in(email, "not-it")
        assert (answer.status_code, answer.json()["error"]["code"]) == (401, "wrong_password")
        assert LoginActivity.objects.filter(email_attempted=email, result="failed").exists()
    # Platform staff belong to no hospital, so there is nothing for them here.
    assert sign_in("owner@platform.test", "platform-pass-123").status_code == 401


def test_passwords_cannot_be_guessed_at(counting, alpha):
    tries = [sign_in(password=f"guess-{n}").status_code for n in range(9)]
    assert tries == [401] * 8 + [429]
    assert sign_in().status_code == 429


def test_a_refresh_token_is_good_once(pair, tenant_a):
    second = Caller().post("auth/refresh/", refresh=pair["refresh"]).json()
    assert Caller(second["access"]).get("me/").status_code == 200
    # Somebody has the first one still. Nobody can say who, so it ends for everybody.
    assert Caller().post("auth/refresh/", refresh=pair["refresh"]).status_code == 401
    assert Caller(second["access"]).get("me/").status_code == 401
    assert Caller().post("auth/refresh/", refresh=second["refresh"]).status_code == 401
    assert ApiSession._base_manager.get().revoked_at


def test_signing_out_a_new_password_and_a_closed_account_work_at_once(alpha, pair, user_a):
    caller = Caller(pair["access"])
    assert caller.get("me/").status_code == 200
    assert caller.post("auth/sign-out/").status_code == 204
    assert caller.get("me/").status_code == 401

    caller, fresh = Caller(sign_in().json()["access"]), sign_in().json()["refresh"]
    user_a.set_password("another-pass-456")
    user_a.save()
    assert caller.get("me/").status_code == 401
    assert Caller().post("auth/refresh/", refresh=fresh).status_code == 401

    caller = Caller(sign_in(password="another-pass-456").json()["access"])
    assert caller.get("me/").status_code == 200
    user_a.is_active = False
    user_a.save()
    assert caller.get("me/").status_code == 401


def test_a_token_nobody_here_made_is_no_token(pair, tenant_a, tenant_b, user_a, user_b):
    real = jwt.decode(pair["access"], options={"verify_signature": False})
    assert set(real) == {"iss", "sub", "tenant", "sid", "iat", "exp"}, "and it says nothing about them"

    def refused(claims, key=django_settings.SECRET_KEY * 2, algorithm="HS256"):
        return Caller(jwt.encode(claims, key, algorithm=algorithm)).get("me/").status_code == 401

    assert refused(real) and refused(real, key="", algorithm="none")
    ours = keys._signing_key()
    assert refused({**real, "tenant": tenant_b.pk}, ours)
    assert refused({**real, "sub": str(user_b.pk)}, ours)
    assert refused({**real, "exp": timezone.now() - timedelta(seconds=1)}, ours)
    assert refused({name: value for name, value in real.items() if name != "exp"}, ours)
    # The refresh token is for refreshing and nothing else, and a key is not one.
    assert Caller(pair["refresh"]).get("me/").status_code == 401


def test_a_hospital_without_the_api_cannot_be_signed_in_to(user_a, tenant_a):
    answer = sign_in()
    assert (answer.status_code, answer.json()["error"]["code"]) == (403, "not_in_plan")


# ------------------------------------------------------------------------- patients


PERSON = {
    "full_name": "Karim Uddin",
    "gender": "male",
    "date_of_birth": "1988-02-03",
    "phone": "+8801711222333",
}


def test_a_patient_is_registered_like_at_the_desk(alpha, tenant_a, branch_a):
    answer = alpha.post("patients/", **PERSON, mrn="MINE-1", is_deceased=True)
    assert answer.status_code == 201, answer.content
    said = answer.json()
    assert said["mrn"] and said["mrn"] != "MINE-1" and said["is_deceased"] is False
    assert said["branch"] == branch_a.pk
    with tenant_context(tenant_a):
        assert Patient.objects.get(pk=said["id"]).registered_by is None

    again = alpha.post("patients/", **PERSON)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "possible_duplicate")
    assert [match["id"] for match in again.json()["error"]["matches"]] == [said["id"]]
    assert alpha.post("patients/", **PERSON, confirm_duplicate=True).status_code == 201


def test_what_is_wrong_with_it_is_said_field_by_field(alpha, patient):  # noqa: F811
    answer = alpha.post("patients/", full_name="", gender="none", date_of_birth="2999-01-01", phone="abc")
    assert answer.status_code == 400
    assert set(answer.json()["error"]["fields"]) == {"full_name", "gender", "date_of_birth", "phone"}
    assert alpha.post("patients/").json()["error"]["code"] == "invalid"
    assert alpha.patch(f"patients/{patient.pk}/", date_of_birth="2999-01-01").status_code == 400
    broken = alpha.client.post(
        "/api/v1/patients/", "{not json", content_type="application/json", headers=alpha.headers
    )
    assert (broken.status_code, broken.json()["error"]["code"]) == (400, "parse_error")


def test_a_patients_details_are_changed_and_only_those_sent(alpha, tenant_a, patient):  # noqa: F811
    answer = alpha.patch(f"patients/{patient.pk}/", city="Sylhet", mrn="X", died_on="2020-01-01")
    assert (answer.status_code, answer.json()["city"]) == (200, "Sylhet")
    with tenant_context(tenant_a):
        now = Patient.objects.get(pk=patient.pk)
    assert (now.mrn, now.full_name, now.died_on) == (patient.mrn, patient.full_name, None)


def test_a_merged_record_points_at_the_one_that_is_left(
    alpha, tenant_a, branch_a, patient, admin_a  # noqa: F811
):
    from apps.patients.services import merge_patients

    other = make_patient(tenant_a, branch_a, name="Rahima Begum")
    with tenant_context(tenant_a):
        merge_patients(keep=patient, merge=other, actor=admin_a, reason="Same person")
    assert alpha.get("patients/").json()["count"] == 1
    assert alpha.get(f"patients/{other.pk}/").json()["merged_into"] == patient.pk
    answer = alpha.patch(f"patients/{other.pk}/", city="Sylhet")
    assert (answer.status_code, answer.json()["error"]["code"]) == (409, "merged")


def test_lists_are_paged_searched_and_kept_up_with(alpha, tenant_a, branch_a):
    made = [make_patient(tenant_a, branch_a, name=f"Person {n}") for n in range(5)]
    first = alpha.get("patients/", page_size=2).json()
    assert (first["count"], len(first["results"])) == (5, 2)
    seen, page = [row["id"] for row in first["results"]], first["next"]
    while page:
        said = alpha.client.get(page, headers=alpha.headers).json()
        seen, page = seen + [row["id"] for row in said["results"]], said["next"]
    assert sorted(seen) == sorted(p.pk for p in made)

    assert [row["full_name"] for row in alpha.get("patients/", search="person 3").json()["results"]] == [
        "Person 3"
    ]
    assert alpha.get("patients/", mrn=made[1].mrn).json()["results"][0]["id"] == made[1].pk
    cut = timezone.now()
    with tenant_context(tenant_a):
        made[0].save()
    assert [row["id"] for row in alpha.get("patients/", updated_since=cut.isoformat()).json()["results"]] == [
        made[0].pk
    ]
    assert alpha.get("patients/", updated_since="soon").status_code == 400
    assert alpha.get("patients/", page_size=5000).json()["count"] == 5
    assert alpha.get("patients/", page=99).status_code == 404


def test_a_longer_list_takes_no_more_questions(everything, alpha, tenant_a, branch_a):
    def asked(name):
        with CaptureQueriesContext(
            connection,
        ) as found:
            assert alpha.get(f"{name}/").status_code == 200
        return len(found)

    before = {name: asked(name) for name in LISTS}
    with tenant_context(tenant_a):
        for n in range(3):
            who = make_patient(tenant_a, branch_a, name=f"More {n}")
            everything.test("100", who=who)
            everything.pay(everything.bill("100", who=who), "100")
            note = Consultation.objects.create(
                tenant=tenant_a,
                patient=who,
                doctor=Doctor.objects.first(),
                branch=branch_a,
                status=ConsultationStatus.SIGNED,
            )
            Prescription.objects.create(
                tenant=tenant_a, consultation=note, patient=who, doctor=Doctor.objects.first()
            )
    for name in ("patients", "consultations", "prescriptions", "lab-orders", "bills", "receipts"):
        assert asked(name) <= before[name], name


# --------------------------------------------------------------------- appointments


@pytest.fixture
def booked(alpha, tenant_a, branch_a, doctor, patient):  # noqa: F811
    clinic(tenant_a, branch_a, doctor)
    return alpha.post(
        "appointments/", patient=patient.pk, doctor=doctor.pk, start_at=tomorrow(), reason="Cough"
    )


def test_booking_a_time_the_doctor_has(alpha, booked, tenant_a, patient, doctor, branch_a):  # noqa: F811
    assert booked.status_code == 201, booked.content
    said = booked.json()
    assert (said["patient_name"], said["status"], said["source"]) == (patient.full_name, "booked", "api")
    slots = alpha.get(f"doctors/{doctor.pk}/slots/", date=tomorrow().date()).json()
    assert datetime.fromisoformat(slots[0]["start"]) == tomorrow()
    assert (slots[0]["free"], slots[0]["is_open"], slots[1]["is_open"]) == (0, False, True)
    assert alpha.get(f"doctors/{doctor.pk}/slots/", date="soon").status_code == 400
    assert alpha.get(f"doctors/{doctor.pk}/slots/", branch="999").status_code == 400


def test_a_time_is_refused_for_the_desks_own_reasons(
    alpha, booked, tenant_a, branch_a, doctor, patient  # noqa: F811
):
    def book(who, when):
        answer = alpha.post("appointments/", patient=who.pk, doctor=doctor.pk, start_at=when)
        return answer.status_code, answer.json()["error"]["code"]

    other = make_patient(tenant_a, branch_a, name="Somebody Else")
    assert book(patient, tomorrow(10)) == (409, "conflict"), "twice in a day"
    assert book(other, tomorrow()) == (409, "conflict"), "full"
    assert book(other, tomorrow(20)) == (409, "conflict"), "no clinic"
    assert book(other, timezone.now() - timedelta(days=3)) == (409, "conflict"), "gone"
    with tenant_context(tenant_a):
        assert Appointment.objects.count() == 1


def test_moving_and_cancelling(alpha, booked, tenant_a):
    pk = booked.json()["id"]
    moved = alpha.post(f"appointments/{pk}/reschedule/", start_at=tomorrow(10, 0), reason="Late bus")
    assert moved.status_code == 200, moved.content
    assert datetime.fromisoformat(moved.json()["start_at"]) == tomorrow(10)
    assert alpha.post(f"appointments/{pk}/reschedule/", start_at=tomorrow(22)).status_code == 409
    for _twice in range(2):
        answer = alpha.post(f"appointments/{pk}/cancel/", reason="Better now")
        assert (answer.status_code, answer.json()["status"]) == (200, "cancelled")
    assert alpha.post(f"appointments/{pk}/reschedule/", start_at=tomorrow(11)).status_code == 409
    with tenant_context(tenant_a):
        Appointment.objects.filter(pk=pk).update(status="no_show")
    assert alpha.post(f"appointments/{pk}/cancel/").status_code == 409


def test_a_member_of_staff_is_written_down_as_having_booked_it(  # noqa: PLR0913
    alpha, pair, tenant_a, branch_a, doctor, patient, user_a  # noqa: F811
):
    clinic(tenant_a, branch_a, doctor)
    answer = Caller(pair["access"]).post(
        "appointments/", patient=patient.pk, doctor=doctor.pk, start_at=tomorrow()
    )
    assert answer.json()["source"] == "counter"
    with tenant_context(tenant_a):
        assert Appointment.objects.get().booked_by == user_a


# ------------------------------------------------------------- what is not ready yet


def test_a_note_is_given_out_once_it_is_signed(alpha, tenant_a, branch_a, doctor, patient):  # noqa: F811
    with tenant_context(tenant_a):
        note = Consultation.objects.create(
            tenant=tenant_a, patient=patient, doctor=doctor, branch=branch_a, chief_complaint="Not sure yet"
        )
        Prescription.objects.create(tenant=tenant_a, consultation=note, patient=patient, doctor=doctor)
    for name in ("consultations", "prescriptions"):
        assert alpha.get(f"{name}/").json()["count"] == 0
    with tenant_context(tenant_a):
        notes.sign(note, actor=doctor.user)
    assert alpha.get(f"consultations/{note.pk}/").json()["chief_complaint"] == "Not sure yet"
    assert alpha.get("prescriptions/").json()["count"] == 1


def test_results_are_given_out_once_they_are_released(alpha, desk, tenant_a, admin_a):  # noqa: F811
    from apps.lab.models import LabParameter, LabResult

    order = desk.test("600")
    with tenant_context(tenant_a):
        test = order.items.get().test
        parameter = LabParameter.objects.create(tenant=tenant_a, test=test, name="Haemoglobin", unit="g/dL")
        LabResult.objects.create(
            tenant=tenant_a, order=order, test=test, parameter=parameter, value_numeric=D("5.1"), flag="LL"
        )
    said = alpha.get(f"lab-orders/{order.pk}/")
    assert (said.json()["results"], said.json()["has_critical"]) == (None, None)
    assert "5.1" not in said.content.decode()
    with tenant_context(tenant_a):
        LabOrder.objects.filter(pk=order.pk).update(status="released", released_at=timezone.now())
    said = alpha.get(f"lab-orders/{order.pk}/").json()
    assert said["has_critical"] is True
    assert [(r["parameter"], r["value"], r["flag"]) for r in said["results"]] == [
        ("Haemoglobin", "5.1", "LL")
    ]


def test_a_bill_is_given_out_once_it_is_issued(alpha, desk, tenant_a):  # noqa: F811
    bill = desk.bill("1000")
    assert alpha.get("bills/").json()["count"] == 0
    assert alpha.get(f"bills/{bill.pk}/").status_code == 404
    receipt = desk.pay(bill, "400")
    said = alpha.get(f"bills/{bill.pk}/").json()
    assert (said["total"], said["paid"], said["due"]) == ("1000.00", "400.00", "600.00")
    assert [line["amount"] for line in said["lines"]] == ["1000.00"]
    assert alpha.get("bills/", owing="true").json()["count"] == 1
    assert alpha.get("bills/", owing="false").json()["count"] == 0
    assert alpha.get(f"receipts/{receipt.pk}/").json()["parts"][0]["amount"] == "400.00"


# ------------------------------------------------------------------------- webhooks


URL = "https://hooks.example.com/hms"


@pytest.fixture
def listener(monkeypatch):
    """Somebody else's server, and what it was sent."""

    class Listener:
        status, said, calls = 200, "ok", []

        def request(self, method, url, *, text=None, headers=None, **_more):
            self.calls.append((url, text, headers))
            if self.status is None:
                raise wire.WireError("It did not answer.", maybe=True)
            return wire.Answer(self.status, self.said)

    found = Listener()
    found.calls = []
    monkeypatch.setattr(wire, "request", found.request)
    return found


@pytest.fixture
def hook(alpha, tenant_a, admin_a):
    with tenant_context(tenant_a):
        return Webhook.objects.create(
            tenant=tenant_a, name="Ours", url=URL, events=list(EVENTS), secret=hooks.new_secret()
        )


def deliveries(tenant):
    with tenant_context(tenant):
        return list(Delivery.objects.order_by("pk"))


def test_a_message_says_what_happened_and_nothing_about_the_patient(  # noqa: PLR0913
    hook, listener, booked, tenant_a, alpha, patient  # noqa: F811
):
    hooks.send_waiting(tenant_a)
    said = {json.loads(text)["event"]: (json.loads(text), text) for _url, text, _headers in listener.calls}
    assert "appointment.booked" in said
    for _parsed, text in said.values():
        for private in (patient.full_name, patient.phone, patient.mrn, "Cough"):
            assert private not in text
    body = said["appointment.booked"][0]
    assert (body["hospital"], body["data"]["id"]) == ("alpha", booked.json()["id"])
    # And what it points to can be read with a key.
    assert alpha.client.get(body["data"]["url"], headers=alpha.headers).json()["reason"] == "Cough"


def test_every_event_is_told_and_leads_somewhere(
    everything, hook, alpha, tenant_a, admin_a, doctor  # noqa: F811
):
    """Each thing really done, and not only announced by the test."""
    from apps.ipd import leaving
    from apps.lab import services as lab
    from apps.lab.models import LabParameter

    from .test_ipd import see_off

    with tenant_context(tenant_a):
        who = make_patient(tenant_a, everything.branch, name="Event Person")
        from apps.appointments.services import book, cancel, reschedule

        made = book(
            tenant=tenant_a, patient=who, doctor=doctor, branch=everything.branch, start_at=tomorrow()
        )
        cancel(reschedule(made, start_at=tomorrow(10)))
        everything.pay(everything.bill("100", who=who), "100")
        order = everything.test("100", who=who)
        parameter = LabParameter.objects.create(tenant=tenant_a, test=order.items.get().test, name="Hb")
        lab.collect_sample(order, actor=admin_a)
        lab.enter_results(order, {parameter.pk: "12"}, actor=admin_a)
        lab.verify(order, actor=admin_a)
        lab.release(order, actor=admin_a)
        see_off(who.admissions.first() or leaving.Admission.objects.first(), doctor)
    told = {row.event: json.loads(row.body)["data"]["url"] for row in deliveries(tenant_a)}
    assert set(EVENTS) - set(told) <= {"admission.started"}, "that one happened before the webhook was there"
    for event, url in told.items():
        assert alpha.client.get(url, headers=alpha.headers).status_code == 200, event


def test_only_what_was_asked_for_goes_and_only_to_that_hospital(hook, tenant_a, branch_a, tenant_b, branch_b):
    with tenant_context(tenant_a):
        Webhook.objects.filter(pk=hook.pk).update(events=["bill.issued"])
    make_patient(tenant_a, branch_a)
    assert deliveries(tenant_a) == []
    with tenant_context(tenant_a):
        Webhook.objects.filter(pk=hook.pk).update(events=["patient.registered"])
    make_patient(tenant_b, branch_b)
    assert deliveries(tenant_a) == deliveries(tenant_b) == []
    make_patient(tenant_a, branch_a, name="Another One")
    assert [row.event for row in deliveries(tenant_a)] == ["patient.registered"]


def test_what_did_not_happen_is_not_told(hook, tenant_a, branch_a):
    with pytest.raises(RuntimeError), transaction.atomic():
        make_patient(tenant_a, branch_a)
        raise RuntimeError
    assert deliveries(tenant_a) == []


def test_the_receiver_can_tell_it_is_from_us(hook, listener, tenant_a, branch_a):
    make_patient(tenant_a, branch_a)
    assert hooks.send_waiting(tenant_a) == (1, 0)
    url, text, headers = listener.calls[0]
    when, mark = (part.split("=", 1)[1] for part in headers["HMS-Signature"].split(","))
    ours = hmac.new(hook.secret.encode(), f"{when}.{text}".encode(), hashlib.sha256).hexdigest()
    assert (url, mark) == (URL, ours)
    assert abs(int(when) - timezone.now().timestamp()) < 60
    assert headers["HMS-Delivery"] == json.loads(text)["id"]
    # The example in the handbook has to work too, since that is what people will paste.
    handbook = (django_settings.BASE_DIR / "docs" / "API.md").read_text(encoding="utf-8")
    example = {}
    exec(handbook.split("```python\n", 1)[1].split("```", 1)[0], example)
    check = example["is_from_the_hospital"]
    assert check(hook.secret, headers["HMS-Signature"], text.encode())
    assert not check(hook.secret, headers["HMS-Signature"], text.encode() + b" ")


def test_it_is_tried_again_and_given_up_in_the_end(hook, listener, tenant_a, branch_a):
    listener.status = 503
    make_patient(tenant_a, branch_a)
    make_patient(tenant_a, branch_a, name="Second One")
    assert hooks.send_waiting(tenant_a) == (0, 1), "the second waits: the address is not answering"
    assert hooks.send_waiting(tenant_a) == (0, 1), "and the first is not due again yet"
    with tenant_context(tenant_a):
        hook.refresh_from_db()
        assert hook.state == "failing"
        for _n in hooks.WAITS:
            Delivery.objects.filter(state="waiting").update(send_at=timezone.now())
            for row in Delivery.objects.filter(state="waiting"):
                hooks.deliver(row)
        assert {row.state for row in Delivery.objects.all()} == {DeliveryState.FAILED}
        listener.status = 200
        hooks.send_again(Delivery.objects.first())
        hook.refresh_from_db()
        assert hook.state == "on"
    assert len({json.loads(text)["id"] for _url, text, _headers in listener.calls}) == 2


def test_an_address_that_never_answers_is_switched_off_and_somebody_told(
    hook, listener, tenant_a, branch_a, admin_a
):
    listener.status = None
    with tenant_context(tenant_a):
        Webhook.objects.update(failing_since=timezone.now() - hooks.GIVE_UP_AFTER - timedelta(hours=1))
    make_patient(tenant_a, branch_a)
    hooks.send_waiting(tenant_a)
    with tenant_context(tenant_a):
        hook.refresh_from_db()
        assert not hook.is_active
        assert "not answered for three days" in Notice.objects.get(user=admin_a).text
        assert not Delivery.objects.filter(state="waiting").exists()


def test_one_cut_off_half_way_goes_again_and_old_ones_are_dropped(hook, listener, tenant_a, branch_a):
    make_patient(tenant_a, branch_a)
    long_ago = timezone.now() - timedelta(days=40)
    with tenant_context(tenant_a):
        Delivery.objects.update(state="sending", updated_at=timezone.now() - timedelta(hours=1))
        assert hooks.send_waiting(tenant_a) == (1, 0)
        Delivery.objects.update(created_at=long_ago)
        hooks.send_waiting(tenant_a)
        assert not Delivery.objects.exists()


def test_the_command_and_the_timed_task_both_send(hook, listener, tenant_a, branch_a):
    from django.core.management import call_command

    from apps.api.tasks import send_webhooks

    make_patient(tenant_a, branch_a)
    call_command("send_webhooks")
    make_patient(tenant_a, branch_a, name="Second One")
    assert send_webhooks()["alpha"] == (1, 0)
    assert len(listener.calls) == 2


# ---------------------------------------------------------------- the hospital's pages


def page(name, *args):
    return reverse(f"integrations:{name}", args=args)


def test_a_key_is_made_on_the_page_and_shown_there_once(client, alpha, admin_a, tenant_a):
    client.force_login(admin_a)
    answer = client.post(page("key_add"), {"name": "Website", "scopes": ["appointments:write"]})
    assert answer.status_code == 200 and answer["Cache-Control"] == "no-store"
    secret = answer.context["secret"]
    assert secret in answer.content.decode()
    assert Caller(secret).get("appointments/").status_code == 200
    with tenant_context(tenant_a):
        row = ApiKey.objects.get(name="Website")
    assert secret not in client.get(row.get_absolute_url()).content.decode()
    client.post(row.get_absolute_url(), {"action": "stop"})
    assert Caller(secret).get("appointments/").status_code == 401


def test_the_form_offers_only_what_they_may_do_themselves(client, alpha, user_b, tenant_b, grant, branch_b):
    switch_on(tenant_b)
    client.force_login(grant(user_b, "api.add_apikey", "api.view_apikey", "patients.view_patient"))
    form = client.get(page("key_add")).content.decode()
    assert 'value="patients:read"' in form and 'value="billing:read"' not in form
    answer = client.post(page("key_add"), {"name": "More", "scopes": ["patients:read", "billing:read"]})
    assert answer.status_code == 400


def test_a_webhook_from_start_to_finish(client, alpha, admin_a, tenant_a, listener):
    client.force_login(admin_a)
    for bad in ("http://example.com/x", "https://user:pw@example.com/", "ftp://example.com"):
        answer = client.post(page("webhook_add"), {"name": "Bad", "url": bad, "events": ["bill.issued"]})
        assert answer.status_code == 400, bad
    assert client.post(page("webhook_add"), {"name": "Bad", "url": URL}).status_code == 400
    made = client.post(page("webhook_add"), {"name": "Accounts", "url": URL, "events": ["bill.issued"]})
    with tenant_context(tenant_a):
        hook = Webhook.objects.get()
    assert made["Location"] == hook.get_absolute_url()
    assert hook.secret in client.get(hook.get_absolute_url()).content.decode()

    client.post(hook.get_absolute_url(), {"action": "test"})
    assert json.loads(listener.calls[0][1])["event"] == "test.ping"
    row = deliveries(tenant_a)[0]
    assert row.state == DeliveryState.DONE
    client.post(hook.get_absolute_url(), {"action": "again", "delivery": row.pk})
    assert len(listener.calls) == 2

    old = hook.secret
    client.post(hook.get_absolute_url(), {"action": "secret"})
    hook.refresh_from_db()
    assert hook.secret != old
    edited = {"name": "Accounts", "url": f"{URL}/2", "events": ["bill.issued", "payment.received"]}
    client.post(page("webhook_edit", hook.pk), edited)
    hook.refresh_from_db()
    assert (hook.url, hook.is_active, hook.events) == (f"{URL}/2", False, edited["events"])
    client.post(hook.get_absolute_url(), {"action": "remove"})
    assert deliveries(tenant_a) == []


def test_the_hospital_sees_who_is_signed_in_and_signs_them_out(client, pair, admin_a, tenant_a):
    client.force_login(admin_a)
    assert "Ward phone" in client.get(page("sessions_data"), {"draw": 1}).content.decode()
    with tenant_context(tenant_a):
        session = ApiSession.objects.get()
    assert client.get(page("session", session.pk)).status_code == 200
    client.post(page("session", session.pk), {"action": "stop"})
    assert Caller(pair["access"]).get("me/").status_code == 401


def test_these_pages_are_the_administrators_and_each_hospitals_own(
    client, hook, admin_b, signed_in_as  # noqa: F811
):
    with tenant_context(hook.tenant):
        key = ApiKey.objects.first()
    for role in ("Doctor", "Receptionist", "Accountant"):
        for name in ("keys", "sessions", "webhooks", "key_add", "webhook_add"):
            assert signed_in_as(role).get(page(name)).status_code == 403, (role, name)
    client.force_login(admin_b)
    assert client.get(page("webhook", hook.pk)).status_code == 404
    assert client.get(page("webhook_edit", hook.pk)).status_code == 404
    assert client.get(page("key", key.pk)).status_code == 404
    assert client.post(page("key", key.pk), {"action": "stop"}).status_code == 404
    assert "Your plan does not include" in client.get(page("keys")).content.decode()
    answer = client.post(page("key_add"), {"name": "Website", "scopes": ["patients:read"]})
    assert answer.status_code == 400


# --------------------------------------------------------------- what it says of itself


def test_the_description_covers_every_list_and_needs_no_key(client):
    answer = client.get("/api/schema/", {"format": "json"})
    said = json.loads(answer.content)
    for name in LISTS:
        assert f"/api/v1/{name}/" in said["paths"] and f"/api/v1/{name}/{{id}}/" in said["paths"]
    assert "409" in said["paths"]["/api/v1/appointments/"]["post"]["responses"]
    for calls in said["paths"].values():
        for call in calls.values():
            assert call["summary"] and call["tags"] != ["v1"]
    assert b"swagger-ui" in client.get("/api/docs/").content


def test_the_description_has_nothing_left_to_guess():
    """Warnings mean the docs say less than, or something other than, what is sent."""
    from drf_spectacular.drainage import GENERATOR_STATS
    from drf_spectacular.generators import SchemaGenerator

    with GENERATOR_STATS.silence():
        SchemaGenerator().get_schema(request=None, public=True)
        assert not GENERATOR_STATS


def test_the_handbook_names_every_scope_event_and_list():
    handbook = (django_settings.BASE_DIR / "docs" / "API.md").read_text(encoding="utf-8")
    for word in [*SCOPES, *EVENTS, *(f"/{name}/" for name in LISTS)]:
        assert f"`{word}`" in handbook, word


def test_a_wrong_address_is_answered_in_json(alpha, settings):
    for path in ("/api/v1/nonsense/", "/api/nonsense", "/api/v1/patients/999999/", "/api/v1/patients/abc/"):
        answer = alpha.client.get(path, headers=alpha.headers)
        assert (answer.status_code, answer.json()["error"]["code"]) == (404, "not_found"), path


def test_a_fault_of_ours_is_answered_in_json_and_gives_nothing_away(alpha, monkeypatch):
    from apps.api import views

    def broken():
        raise RuntimeError("the secret of it")

    monkeypatch.setattr(views.BranchViewSet, "rows", broken)
    alpha.client.raise_request_exception = False
    answer = alpha.get("branches/")
    assert (answer.status_code, answer.json()["error"]["code"]) == (500, "our_fault")
    assert b"secret" not in answer.content


def test_nothing_is_kept_in_anybodys_cache(
    alpha,
):
    assert alpha.get("patients/")["Cache-Control"] == "no-store"


def test_an_issued_bill_is_told_once(hook, desk, tenant_a):  # noqa: F811
    bill = ledger.issue(desk.bill("100"), actor=desk.cashier)
    ledger.issue(bill, actor=desk.cashier)
    assert [row.event for row in deliveries(tenant_a)].count("bill.issued") == 1


def test_the_audit_trail_names_the_key_that_made_a_change(tenant_a, alpha, everything):
    from apps.audit.models import AuditEntry

    who = first_ids(alpha)["patients"][0]
    assert alpha.patch(f"patients/{who}/", full_name="Renamed By Key").status_code == 200
    entry = AuditEntry.objects.filter(model="patients.patient", object_id=str(who), action="update").latest(
        "at"
    )
    assert entry.who == "API key: Everything" and entry.user is None
    assert entry.changes["full_name"][1] == "Renamed By Key"
