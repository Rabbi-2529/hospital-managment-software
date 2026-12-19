"""The operation theatre: the diary, the pauses, the store cupboard and the note."""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

import pytest

from apps.core.tenancy import tenant_context
from apps.ipd import billing, ward
from apps.ipd.leaving import draft_from_record
from apps.ipd.models import WardRound
from apps.masters.models import Medicine, Service, ServiceCategory
from apps.pharmacy import stock
from apps.pharmacy.models import Store
from apps.theatre import services
from apps.theatre.models import (
    ChecklistItem,
    OperationNote,
    Procedure,
    Stage,
    Surgery,
    SurgeryItem,
    SurgeryStatus,
    Theatre,
)

from .test_ipd import admit, doctor, make_patient, patient, signed_in_as, stay, wards  # noqa: F401

pytestmark = pytest.mark.django_db

D = Decimal


@pytest.fixture
def room(tenant_a, branch_a, doctor):  # noqa: F811
    """One theatre, one operation at 25,000, and a cupboard with sutures and plates."""
    with tenant_context(tenant_a):
        stock.ensure_default_store(tenant_a, branch_a)
        services.ensure_default_theatre(tenant_a, branch_a)
        category = ServiceCategory.objects.create(tenant=tenant_a, name="Surgery", code="SURG")

        class Room:
            tenant = tenant_a
            branch = branch_a
            theatre = Theatre.objects.get()
            store = Store.objects.get(code="OT")
            surgeon = doctor
            hernia = Procedure.objects.create(
                tenant=tenant_a,
                name="Hernia repair",
                minutes=60,
                has_side=True,
                service=Service.objects.create(
                    tenant=tenant_a, category=category, name="Hernia", code="HER", base_price=D("25000")
                ),
            )
            suture = Medicine.objects.create(tenant=tenant_a, brand_name="Vicryl", dose_form="device")
            mesh = Medicine.objects.create(tenant=tenant_a, brand_name="Mesh", dose_form="device")

            @staticmethod
            def ask(patient, **extra):  # noqa: F811
                extra.setdefault("side", "left")
                return services.request_surgery(
                    tenant=tenant_a,
                    branch=branch_a,
                    patient=patient,
                    procedure=Room.hernia,
                    surgeon=extra.pop("surgeon", doctor),
                    diagnosis="Inguinal hernia",
                    **extra,
                )

        for medicine, price in ((Room.suture, "150"), (Room.mesh, "4000")):
            stock.add_opening_stock(
                Room.store,
                medicine=medicine,
                batch_no="T1",
                expires_on=timezone.localdate() + timedelta(days=300),
                units=10,
                sale_price=D(price),
            )
        yield Room


def soon(hours=2):
    return (timezone.now() + timedelta(hours=hours)).replace(second=0, microsecond=0)


def agree(surgery, stage, note=""):
    ticked = ChecklistItem.objects.filter(stage=stage).values_list("pk", flat=True)
    return services.record_check(surgery, stage, ticked=ticked, note=note)


def consent_for(admission, refused=False):
    form = ward.prepare_consent(admission, title="Hernia repair", body="I agree.")
    ward.answer_consent(form, signed_by_name="Rahima", witness_name="Nurse Lima", is_refused=refused)
    return form


def ready(surgery, admission, theatre, at=None):
    """Booked, consented and signed in."""
    services.book(surgery, theatre=theatre, starts_at=at or soon())
    services.attach_consent(surgery, consent_for(admission))
    agree(surgery, Stage.PRE_OP)
    agree(surgery, Stage.SIGN_IN)
    return surgery


def operate(surgery, admission, theatre):
    ready(surgery, admission, theatre)
    services.start(surgery)
    agree(surgery, Stage.TIME_OUT)
    agree(surgery, Stage.SIGN_OUT)
    return services.finish(surgery)


# ------------------------------------------------------------------ the request


def test_the_side_has_to_be_said(room, patient):  # noqa: F811
    with pytest.raises(ValidationError, match="Say which side"):
        room.ask(patient, side="")
    Procedure.objects.update(has_side=False)
    room.hernia.refresh_from_db()
    with pytest.raises(ValidationError, match="has no side"):
        room.ask(patient)
    Procedure.objects.update(has_side=True)
    room.hernia.refresh_from_db()


def test_the_same_operation_is_not_asked_for_twice(room, patient):  # noqa: F811
    first = room.ask(patient)
    assert first.number.startswith("OT")
    with pytest.raises(ValidationError, match=first.number):
        room.ask(patient)
    room.ask(patient, side="right")


# -------------------------------------------------------------------- the diary


def test_a_theatre_holds_one_operation_and_then_is_cleaned(room, patient):  # noqa: F811
    start = soon()
    services.book(room.ask(patient), theatre=room.theatre, starts_at=start)
    other = room.ask(make_patient(room.tenant, room.branch, name="Karim", gender="male"))
    # An hour's operation and half an hour's cleaning: 89 minutes is too soon, 90 is not.
    with pytest.raises(ValidationError, match="30 minutes to clean"):
        services.book(other, theatre=room.theatre, starts_at=start + timedelta(minutes=89))
    services.book(other, theatre=room.theatre, starts_at=start + timedelta(minutes=90))


def test_nobody_can_be_in_two_theatres(room, patient, user_b, admin_a):  # noqa: F811
    second = Theatre.objects.create(tenant=room.tenant, branch=room.branch, name="Theatre 2")
    start = soon()
    services.book(room.ask(patient), theatre=room.theatre, starts_at=start)
    other = room.ask(make_patient(room.tenant, room.branch, name="Karim", gender="male"))
    with pytest.raises(ValidationError, match="Alpha Admin is in"):
        services.book(other, theatre=second, starts_at=start)
    # Their surgeon is free the minute the first one ends; the cleaning is the room's.
    services.book(other, theatre=second, starts_at=start + timedelta(minutes=60))
    mine = room.ask(patient, side="right")
    with pytest.raises(ValidationError, match="The patient has"):
        services.book(mine, theatre=second, starts_at=start + timedelta(minutes=30))


def test_moving_an_operation_does_not_clash_with_itself(room, patient):  # noqa: F811
    surgery = room.ask(patient)
    services.book(surgery, theatre=room.theatre, starts_at=soon())
    moved = services.book(surgery, theatre=room.theatre, starts_at=soon(2.5), minutes=90)
    assert moved.ends_at - moved.starts_at == timedelta(minutes=90)
    with pytest.raises(ValidationError, match="passed"):
        services.book(surgery, theatre=room.theatre, starts_at=soon(-3))


def test_putting_off_frees_the_room_and_the_ward_checks_start_again(room, patient):  # noqa: F811
    surgery = room.ask(patient)
    services.book(surgery, theatre=room.theatre, starts_at=soon())
    agree(surgery, Stage.PRE_OP)
    with pytest.raises(ValidationError, match="Say why"):
        services.put_off(surgery, reason=" ")
    surgery = services.put_off(surgery, reason="No ICU bed")
    assert (surgery.status, surgery.starts_at, surgery.times_put_off) == (SurgeryStatus.REQUESTED, None, 1)
    assert not services.checks_done(surgery)
    assert services.put_off(surgery, reason="Went elsewhere", cancel=True).status == SurgeryStatus.CANCELLED


def test_the_day_plan_places_each_case_and_grows_for_the_night(room, patient):  # noqa: F811
    tomorrow = timezone.localdate() + timedelta(days=1)
    at = timezone.make_aware(timezone.datetime(tomorrow.year, tomorrow.month, tomorrow.day, 14, 0))
    surgery = services.book(room.ask(patient), theatre=room.theatre, starts_at=at)
    plan = services.day_plan(room.branch, tomorrow)
    assert plan["rows"][0]["blocks"] == [{"case": surgery, "left": 50.0, "width": 7.14}]
    assert len(plan["hours"]) == 14 and plan["now"] is None
    services.book(surgery, theatre=room.theatre, starts_at=at + timedelta(hours=9, minutes=30))
    plan = services.day_plan(room.branch, tomorrow)
    assert plan["hours"][-1]["label"] == "23:00"
    # After midnight it is on the next day's page too.
    assert services.day_plan(room.branch, tomorrow + timedelta(days=1))["rows"][0]["blocks"]


# --------------------------------------------------------------------- the pauses


def test_the_pauses_come_in_order_and_cannot_be_jumped(room, stay):  # noqa: F811
    surgery = room.ask(stay.patient)
    services.book(surgery, theatre=room.theatre, starts_at=soon())
    with pytest.raises(ValidationError, match="Before leaving the ward"):
        agree(surgery, Stage.SIGN_IN)
    agree(surgery, Stage.PRE_OP)
    with pytest.raises(ValidationError, match="already done"):
        agree(surgery, Stage.PRE_OP)
    with pytest.raises(ValidationError, match="no signed consent"):
        agree(surgery, Stage.SIGN_IN)
    with pytest.raises(ValidationError, match="Sign in has not been done"):
        services.start(surgery)
    services.attach_consent(surgery, consent_for(stay))
    agree(surgery, Stage.SIGN_IN)
    services.start(surgery)
    with pytest.raises(ValidationError, match="Time out"):
        services.finish(surgery)
    agree(surgery, Stage.TIME_OUT)
    with pytest.raises(ValidationError, match="Sign out"):
        services.finish(surgery)
    agree(surgery, Stage.SIGN_OUT)
    assert services.finish(surgery).status == SurgeryStatus.DONE


def test_an_unticked_check_needs_a_reason(room, patient):  # noqa: F811
    surgery = room.ask(patient)
    services.book(surgery, theatre=room.theatre, starts_at=soon())
    with pytest.raises(ValidationError, match="not ticked"):
        services.record_check(surgery, Stage.PRE_OP, ticked=[])
    check = services.record_check(surgery, Stage.PRE_OP, ticked=[], note="Came straight from emergency")
    assert len(check.answers) == 6 and not any(a["ok"] for a in check.answers)


def test_a_refusal_is_not_a_consent(room, stay):  # noqa: F811
    surgery = room.ask(stay.patient)
    with pytest.raises(ValidationError, match="refused"):
        services.attach_consent(surgery, consent_for(stay, refused=True))
    with pytest.raises(ValidationError, match="not been signed"):
        services.attach_consent(surgery, ward.prepare_consent(stay, title="x", body="y"))
    with pytest.raises(ValidationError, match="Only an emergency"):
        services.attach_consent(surgery, waiver="Busy")


def test_an_emergency_skips_the_ward_checks_and_never_the_sign_in(room, stay):  # noqa: F811
    surgery = room.ask(stay.patient, urgency="emergency")
    services.book(surgery, theatre=room.theatre, starts_at=soon(0))
    services.attach_consent(surgery, waiver="Unconscious, nobody with her. Dr Huq decided.")
    with pytest.raises(ValidationError, match="Sign in"):
        services.start(surgery)
    agree(surgery, Stage.SIGN_IN)
    assert services.start(surgery).status == SurgeryStatus.IN_THEATRE


def test_only_somebody_in_a_bed_is_operated_on_and_one_at_a_time(room, patient, admit):  # noqa: F811
    surgery = room.ask(patient, urgency="emergency")
    services.book(surgery, theatre=room.theatre, starts_at=soon(0))
    services.attach_consent(surgery, waiver="Unconscious")
    agree(surgery, Stage.SIGN_IN)
    with pytest.raises(ValidationError, match="has not been admitted"):
        services.start(surgery)
    admission = admit(patient)
    assert services.start(surgery).admission == admission

    other = make_patient(room.tenant, room.branch, name="Karim", gender="male")
    second = ready(room.ask(other), admit(other, bed="GW2"), room.theatre, at=soon(3))
    with pytest.raises(ValidationError, match="is still in"):
        services.start(second)


# ------------------------------------------------------------- the bill and stock


def test_the_package_covers_sutures_and_never_an_implant(room, stay):  # noqa: F811
    surgery = ready(room.ask(stay.patient), stay, room.theatre)
    with pytest.raises(ValidationError, match="not started"):
        services.use_item(surgery, store=room.store, medicine=room.suture, quantity=2)
    services.start(surgery)
    services.use_item(surgery, store=room.store, medicine=room.suture, quantity=2)
    with pytest.raises(ValidationError, match="serial"):
        services.use_item(surgery, store=room.store, medicine=room.mesh, quantity=1, is_implant=True)
    [mesh] = services.use_item(
        surgery, store=room.store, medicine=room.mesh, quantity=1, is_implant=True, serial_no="LOT-77"
    )
    assert stock.on_hand(room.store, room.suture) == 8
    billing.post_charges(stay)
    assert not stay.charges.filter(kind="theatre").exists(), "nothing is charged until it is done"
    agree(surgery, Stage.TIME_OUT)
    agree(surgery, Stage.SIGN_OUT)
    services.finish(surgery)
    billing.post_charges(stay)
    assert billing.total(stay) == D("29000.00")

    services.put_item_back(mesh, quantity=1)
    with pytest.raises(ValidationError, match="Only 0"):
        services.put_item_back(mesh, quantity=1)
    billing.post_charges(stay)
    assert billing.total(stay) == D("25000.00")
    assert stock.on_hand(room.store, room.mesh) == 10


def test_without_a_package_everything_is_charged(room, stay):  # noqa: F811
    Procedure.objects.update(includes_items=False)
    room.hernia.refresh_from_db()
    surgery = ready(room.ask(stay.patient), stay, room.theatre)
    services.start(surgery)
    services.use_item(surgery, store=room.store, medicine=room.suture, quantity=3)
    agree(surgery, Stage.TIME_OUT)
    agree(surgery, Stage.SIGN_OUT)
    services.finish(surgery)
    billing.post_charges(stay)
    assert billing.total(stay) == D("25450.00")


def test_a_price_change_after_the_operation_does_not_change_the_bill(room, stay):  # noqa: F811
    operate(room.ask(stay.patient), stay, room.theatre)
    Service.objects.filter(code="HER").update(base_price=D("40000"))
    billing.post_charges(stay)
    assert billing.total(stay) == D("25000.00")


# ------------------------------------------------------------------------- note


def test_signing_the_note_locks_it_and_tells_the_ward(room, stay, doctor):  # noqa: F811
    surgery = operate(room.ask(stay.patient), stay, room.theatre)
    with pytest.raises(ValidationError, match="Fill in"):
        services.sign_note(surgery, doctor=doctor)
    services.save_note(surgery, done="Mesh repair", findings="Direct sac", orders="Nil by mouth 6 h")
    services.sign_note(surgery, doctor=doctor)
    with pytest.raises(ValidationError, match="signed"):
        services.save_note(surgery, done="Something else")
    entry = WardRound.objects.get(admission=stay)
    assert entry.plan == "Nil by mouth 6 h" and not entry.is_chargeable
    assert surgery.number in draft_from_record(stay)["procedures"]


def test_only_somebody_who_was_there_signs(room, stay, admin_a, tenant_a):  # noqa: F811
    from django.contrib.auth import get_user_model

    from apps.staff.models import Doctor

    surgery = operate(room.ask(stay.patient), stay, room.theatre)
    services.save_note(surgery, done="a", findings="b", orders="c")
    other = Doctor.objects.create(
        tenant=tenant_a,
        code="D2",
        registration_no="A-2",
        user=get_user_model().objects.create_user(
            email="d2@alpha.test", password="x-pass-12345", full_name="Dr Two", tenant=tenant_a
        ),
    )
    with pytest.raises(ValidationError, match="who was there"):
        services.sign_note(surgery, doctor=other)
    with pytest.raises(ValidationError, match="Only a doctor"):
        services.sign_note(surgery, doctor=None)


# ---------------------------------------------------------------------- screens


def test_an_operation_from_the_screens(room, stay, signed_in_as):  # noqa: F811
    client = signed_in_as("Hospital Admin")
    response = client.post(
        reverse("theatre:add"),
        {
            "patient": stay.patient_id,
            "procedure": room.hernia.pk,
            "side": "left",
            "diagnosis": "Hernia",
            "surgeon": room.surgeon.pk,
            "urgency": "elective",
            "anaesthesia": "spinal",
        },
    )
    surgery = Surgery.objects.get()
    page = reverse("theatre:detail", args=[surgery.pk])
    assert response.url == page
    at = timezone.localtime(soon())
    booking = {"theatre": room.theatre.pk, "starts_at": f"{at:%Y-%m-%dT%H:%M}", "minutes": "60"}
    assert client.get(reverse("theatre:book", args=[surgery.pk])).status_code == 200
    assert client.post(reverse("theatre:book", args=[surgery.pk]), booking).url == page
    client.post(reverse("theatre:consent", args=[surgery.pk]), {"consent": consent_for(stay).pk})

    def check(stage):
        items = list(ChecklistItem.objects.filter(stage=stage).values_list("pk", flat=True))
        assert client.get(page).context["due"] == stage
        client.post(reverse("theatre:check", args=[surgery.pk]), {"stage": stage, "item": items})

    check("pre_op")
    check("sign_in")
    client.post(reverse("theatre:move", args=[surgery.pk]), {"start": "1"})
    use = {"store": room.store.pk, "medicine": room.mesh.pk, "quantity": "1", "is_implant": "on"}
    refused = client.post(reverse("theatre:item_add", args=[surgery.pk]), use)
    assert refused.status_code == 400 and b"needs its serial" in refused.content
    client.post(reverse("theatre:item_add", args=[surgery.pk]), {**use, "serial_no": "L1"})
    assert SurgeryItem.objects.get().serial_no == "L1"
    check("time_out")
    check("sign_out")
    client.post(reverse("theatre:move", args=[surgery.pk]), {"finish": "1"})
    surgery.refresh_from_db()
    assert surgery.status == SurgeryStatus.DONE
    client.post(reverse("theatre:note", args=[surgery.pk]), {"done": "Repair"})
    assert OperationNote.objects.get().done == "Repair"
    for url in [
        page,
        reverse("theatre:diary"),
        reverse("theatre:list"),
        reverse("theatre:data"),
        reverse("theatre:note_print", args=[surgery.pk]),
        reverse("ipd:detail", args=[stay.pk]),
    ]:
        assert client.get(url).status_code == 200, url


def test_who_books_and_who_only_asks(room, patient, signed_in_as):  # noqa: F811
    surgery = room.ask(patient)
    book = reverse("theatre:book", args=[surgery.pk])
    assert signed_in_as("Theatre Manager").get(book).status_code == 200
    client = signed_in_as("Doctor")
    assert client.get(book).status_code == 403
    assert client.get(reverse("theatre:add")).status_code == 200
    assert signed_in_as("Nurse").get(reverse("theatre:add")).status_code == 403
    assert signed_in_as("Receptionist").get(reverse("theatre:diary")).status_code == 403


def test_another_hospitals_operation_cannot_be_opened(room, patient, admin_b, client):  # noqa: F811
    surgery = room.ask(patient)
    client.force_login(admin_b)
    assert client.get(reverse("theatre:detail", args=[surgery.pk])).status_code == 404


def test_an_accountant_is_not_offered_as_the_anaesthetist(room, patient, signed_in_as, user_a):  # noqa: F811
    surgery = room.ask(patient)
    signed_in_as("Accountant")
    form = (
        signed_in_as("Theatre Manager").get(reverse("theatre:book", args=[surgery.pk])).context["form"].fields
    )
    assert not form["anaesthetist"].queryset.exists(), "the only doctor is the surgeon"
    assert "Accountant" in [person.full_name for person in form["technician"].queryset]


def test_the_ward_file_shows_an_operation_asked_for_before_they_came_in(
    room, patient, admit, signed_in_as  # noqa: F811
):
    surgery = room.ask(patient)
    admission = admit(patient)
    assert list(Surgery.objects.for_stay(admission)) == [surgery]
    page = signed_in_as("Doctor").get(reverse("ipd:detail", args=[admission.pk])).content.decode()
    assert surgery.number in page
    assert f"{timezone.localtime(admission.admitted_at):%Y, %H:%M}" in page, "dates are written one way"
