"""Inpatients: beds, the bill, the bedside record and the way out."""

import io
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

import pytest

from apps.core.tenancy import tenant_context
from apps.ipd import billing, leaving, services, ward
from apps.ipd.models import (
    Admission,
    AdmissionStatus,
    BedStay,
    ChargeKind,
    ConsentForm,
    DeathRecord,
    DietOrder,
    MedicationDose,
    MedicationOrder,
    Outcome,
)
from apps.masters.models import Bed, BedStatus, BedType, Block, Floor, Room, Service, ServiceCategory, Ward
from apps.staff.models import Doctor

pytestmark = pytest.mark.django_db


def make_patient(tenant, branch, name="Rahima Khatun", gender="female", years=34):
    from apps.patients.services import register_patient

    with tenant_context(tenant):
        return register_patient(
            tenant=tenant,
            branch=branch,
            full_name=name,
            gender=gender,
            phone="+8801711000111",
            date_of_birth=timezone.localdate() - timedelta(days=365 * years + 30),
        )


@pytest.fixture
def patient(tenant_a, branch_a):
    return make_patient(tenant_a, branch_a)


@pytest.fixture
def doctor(tenant_a, branch_a, user_a):
    with tenant_context(tenant_a):
        return Doctor.objects.create(
            tenant=tenant_a,
            user=user_a,
            code="D001",
            registration_no="A-4411",
            ward_visit_fee=Decimal("500"),
        )


@pytest.fixture
def wards(tenant_a, branch_a):
    """A general ward at 1,000 a night plus 200 nursing, and a cabin at 3,000."""
    with tenant_context(tenant_a):
        category = ServiceCategory.objects.create(tenant=tenant_a, name="Beds", code="BEDX")

        def service(name, code, price):
            return Service.objects.create(
                tenant=tenant_a, category=category, name=name, code=code, base_price=Decimal(price)
            )

        general = BedType.objects.create(
            tenant=tenant_a,
            name="General bed",
            code="GEN-T",
            service=service("General bed", "B-GEN", "1000"),
            nursing_service=service("Nursing care", "N-GEN", "200"),
        )
        cabin = BedType.objects.create(
            tenant=tenant_a, name="Cabin bed", code="CAB-T", service=service("Cabin", "B-CAB", "3000")
        )
        block = Block.objects.create(tenant=tenant_a, branch=branch_a, name="Main", code="MX")
        floor = Floor.objects.create(tenant=tenant_a, block=block, name="First", level=1)
        beds = {}
        for code, gender, kind in (("GW", "mixed", general), ("CW", "mixed", cabin), ("MW", "male", general)):
            room = Room.objects.create(
                tenant=tenant_a,
                number="1",
                ward=Ward.objects.create(
                    tenant=tenant_a, floor=floor, name=f"Ward {code}", code=code, gender=gender
                ),
            )
            for n in "12":
                beds[f"{code}{n}"] = Bed.objects.create(tenant=tenant_a, room=room, bed_type=kind, number=n)
        return beds


@pytest.fixture
def admit(tenant_a, branch_a, doctor, wards):
    def _admit(patient, bed="GW1", days_ago=0, **extra):
        with tenant_context(tenant_a):
            admission = services.admit(
                tenant=tenant_a,
                patient=patient,
                branch=branch_a,
                bed=wards[bed],
                consultant=doctor,
                reason="Fever for a week",
                **extra,
            )
        return back(admission, days_ago) if days_ago else admission

    return _admit


def back(admission, days):
    """Pretend they came in `days` ago."""
    with tenant_context(admission.tenant):
        then = admission.admitted_at - timedelta(days=days)
        Admission.objects.filter(pk=admission.pk).update(admitted_at=then)
        BedStay.objects.filter(admission=admission).update(started_at=then)
        return Admission.objects.get(pk=admission.pk)


@pytest.fixture
def stay(admit, patient):
    return admit(patient)


def status(bed):
    with tenant_context(bed.tenant):
        return Bed.objects.get(pk=bed.pk).status


def sign(admission, doctor):
    leaving.save_summary(admission, final_diagnosis="Enteric fever")
    leaving.sign_summary(admission, doctor=doctor)


def see_off(admission, doctor):
    """The whole ordinary way out."""
    sign(admission, doctor)
    leaving.order_discharge(admission, outcome=Outcome.RECOVERED)
    billing.finalise_bill(admission)
    billing.clear_bill(admission, note="Receipt 12")
    return leaving.release_patient(admission)


@pytest.fixture
def signed_in_as(client, tenant_a):
    from apps.accounts.models import Role
    from apps.accounts.services import ensure_default_roles

    def sign_in(role_name):
        ensure_default_roles(tenant_a)
        email = f"{role_name.replace(' ', '').lower()}@alpha.test"
        user = get_user_model().objects.filter(email=email).first()
        if user is None:
            user = get_user_model().objects.create_user(
                email=email, password="role-pass-123", full_name=role_name, tenant=tenant_a
            )
            with tenant_context(tenant_a):
                user.roles.add(Role.objects.get(tenant=tenant_a, name=role_name))
        client.force_login(user)
        return client

    return sign_in


# ------------------------------------------------------------------------- beds


def test_admitting_fills_the_bed_and_numbers_the_stay(tenant_a, stay, wards):
    assert stay.number.startswith("IPD")
    assert status(wards["GW1"]) == BedStatus.OCCUPIED
    with tenant_context(tenant_a):
        assert stay.current_stay.bed == wards["GW1"]


def test_a_bed_holds_one_person_and_a_person_one_bed(tenant_a, branch_a, stay, patient, admit):
    with pytest.raises(ValidationError, match="already has somebody"):
        admit(make_patient(tenant_a, branch_a, "Selina"))
    with pytest.raises(ValidationError, match="already admitted"):
        admit(patient, "GW2")


def test_a_refused_admission_uses_up_no_bed_and_no_number(tenant_a, patient, admit, wards):
    with pytest.raises(ValidationError, match="men's ward"):
        admit(patient, "MW1")
    assert status(wards["MW1"]) == BedStatus.VACANT
    assert admit(patient).number.endswith("1")


def test_moving_leaves_the_old_bed_to_be_cleaned(tenant_a, stay, wards):
    with pytest.raises(ValidationError, match="why they are moving"):
        services.transfer(stay, bed=wards["CW1"], reason="")
    services.transfer(stay, bed=wards["CW1"], reason="Asked for a cabin")
    assert status(wards["GW1"]) == BedStatus.CLEANING
    assert status(wards["CW1"]) == BedStatus.OCCUPIED
    with tenant_context(tenant_a):
        first, second = BedStay.objects.filter(admission=stay).order_by("started_at")
        assert first.ended_at == second.started_at


def test_nobody_goes_into_a_bed_that_has_not_been_cleaned(stay, wards, admit, tenant_a, branch_a):
    services.transfer(stay, bed=wards["CW1"], reason="Cabin")
    other = make_patient(tenant_a, branch_a, "Selina")
    with pytest.raises(ValidationError, match="being cleaned"):
        admit(other)
    services.move_bed(wards["GW1"], "clean")
    admit(other)


def test_an_occupied_bed_cannot_be_freed_by_hand(stay, wards):
    for action in services.BED_MOVES:
        with pytest.raises(ValidationError):
            services.move_bed(wards["GW1"], action)
    assert status(wards["GW1"]) == BedStatus.OCCUPIED


def test_a_held_bed_is_kept_until_its_time_runs_out(tenant_a, wards, admit, patient):
    held = services.reserve_bed(wards["GW1"], held_for="Mr Rahman from Savar", hours=2)
    with pytest.raises(ValidationError, match="held for"):
        admit(patient)
    with tenant_context(tenant_a):
        type(held).objects.filter(pk=held.pk).update(until=timezone.now() - timedelta(minutes=1))
        assert services.release_lapsed_reservations(tenant_a) == 1
    assert status(wards["GW1"]) == BedStatus.VACANT


def test_a_bed_held_for_a_patient_is_theirs(tenant_a, wards, admit, patient):
    services.reserve_bed(wards["GW1"], patient=patient)
    admit(patient)
    with tenant_context(tenant_a):
        assert not wards["GW1"].reservations.filter(ended_at__isnull=True).exists()


def test_only_an_admission_nobody_acted_on_can_be_cancelled(stay, doctor, wards, admit, patient):
    services.cancel_admission(stay, reason="Wrong patient")
    assert status(wards["GW1"]) == BedStatus.CLEANING
    again = admit(patient, "GW2")
    ward.add_round(again, doctor=doctor, note="Seen")
    with pytest.raises(ValidationError, match="Discharge them"):
        services.cancel_admission(again, reason="Oops")


def test_the_board_does_not_ask_the_database_bed_by_bed(
    tenant_a, branch_a, stay, wards, django_assert_max_num_queries
):
    with tenant_context(tenant_a), django_assert_max_num_queries(3):
        board = services.board(branch=branch_a)
    assert board["bed_count"] == 6
    assert board["occupancy"] == 17


# --------------------------------------------------------------------- the bill


def lines(admission, kind):
    with tenant_context(admission.tenant):
        return list(admission.charges.standing().filter(kind=kind).order_by("charged_on"))


def test_a_night_is_charged_once_however_often_the_job_runs(admit, patient):
    admission = admit(patient, days_ago=3)
    billing.post_charges(admission)
    assert billing.post_charges(admission) == 0
    assert [c.amount for c in lines(admission, ChargeKind.BED)] == [Decimal("1000.00")] * 3
    assert [c.amount for c in lines(admission, ChargeKind.NURSING)] == [Decimal("200.00")] * 3


def test_a_night_costs_what_the_bed_they_slept_in_costs(tenant_a, admit, patient, wards):
    admission = admit(patient, days_ago=3)
    services.transfer(admission, bed=wards["CW1"], reason="Cabin")
    with tenant_context(tenant_a):
        # The move was the day before yesterday; the nights after it are cabin nights.
        moved = timezone.now() - timedelta(days=2)
        BedStay.objects.filter(admission=admission, bed=wards["GW1"]).update(ended_at=moved)
        BedStay.objects.filter(admission=admission, bed=wards["CW1"]).update(started_at=moved)
    billing.post_charges(admission)
    assert [int(c.amount) for c in lines(admission, ChargeKind.BED)] == [1000, 3000, 3000]


def test_the_same_day_costs_one_day_and_only_at_the_end(stay, doctor):
    billing.post_charges(stay)
    assert lines(stay, ChargeKind.BED) == []
    sign(stay, doctor)
    leaving.order_discharge(stay, outcome=Outcome.RECOVERED)
    billing.finalise_bill(stay)
    assert len(lines(stay, ChargeKind.BED)) == 1


def test_a_visit_is_charged_once_a_day_for_coming_and_not_for_being_named(stay, doctor):
    billing.post_charges(stay)
    assert lines(stay, ChargeKind.VISIT) == []
    ward.add_round(stay, doctor=doctor, note="Morning")
    ward.add_round(stay, doctor=doctor, note="Evening")
    billing.post_charges(stay)
    assert [c.amount for c in lines(stay, ChargeKind.VISIT)] == [Decimal("500.00")]


def test_scans_reach_the_bill_and_leave_it_when_cancelled(tenant_a, branch_a, stay, patient):
    from apps.radiology import services as imaging
    from apps.radiology.models import ImagingProcedure, ImagingStudy

    imaging.ensure_default_imaging(tenant_a)
    with tenant_context(tenant_a):
        study = imaging.request_studies(
            tenant=tenant_a,
            patient=patient,
            branch=branch_a,
            procedures=[ImagingProcedure.objects.get(code="US-WA")],
        )[0]
        ImagingStudy.objects.filter(pk=study.pk).update(price=Decimal("1500"))
    billing.post_charges(stay)
    assert [c.amount for c in lines(stay, ChargeKind.IMAGING)] == [Decimal("1500.00")]
    imaging.cancel(study, reason="Not needed")
    billing.post_charges(stay)
    assert lines(stay, ChargeKind.IMAGING) == []


def test_a_struck_out_charge_does_not_come_back_the_next_night(admit, patient):
    admission = admit(patient, days_ago=1)
    billing.post_charges(admission)
    billing.void_charge(lines(admission, ChargeKind.NURSING)[0], reason="Attendant slept in")
    billing.post_charges(admission)
    assert lines(admission, ChargeKind.NURSING) == []
    with tenant_context(admission.tenant):
        assert billing.total(admission) == Decimal("1000.00")


def test_a_total_is_money_and_not_a_bare_number(admit, patient):
    admission = admit(patient, days_ago=1)
    billing.post_charges(admission)
    with tenant_context(admission.tenant):
        assert str(billing.total(admission)) == "1200.00"


def test_the_nightly_job_posts_for_everybody(admit, patient):
    admission = admit(patient, days_ago=2)
    out = io.StringIO()
    call_command("post_ipd_charges", stdout=out)
    assert "4 charges for 1 inpatients" in out.getvalue()
    assert len(lines(admission, ChargeKind.BED)) == 2


# ------------------------------------------------------------------ the bedside


def order(admission, doctor, **kwargs):
    defaults = {"written_as": "Ceftriaxone 1 g", "dose": "1 g", "route": "iv", "times": "08:00, 20:00"}
    return ward.order_medicine(admission, doctor=doctor, **{**defaults, **kwargs})


def running_since(medicine, days):
    with tenant_context(medicine.tenant):
        MedicationOrder.objects.filter(pk=medicine.pk).update(
            started_at=timezone.now() - timedelta(days=days)
        )
        return MedicationOrder.objects.select_related("admission").get(pk=medicine.pk)


def clock(**offset):
    """A due time that far from now, to the minute."""
    return timezone.localtime(timezone.now() + timedelta(**offset)).replace(second=0, microsecond=0)


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("8, 14:00 and 22.00", ["08:00", "14:00", "22:00"]), ("22:00, 08:00, 22:00", ["08:00", "22:00"])],
)
def test_times_are_read_the_way_people_write_them(typed, expected):
    assert ward.parse_times(typed) == expected
    assert len(ward.parse_times("1+0+1")) == 2


def test_a_time_that_is_not_one_is_refused():
    with pytest.raises(ValidationError, match="25:00"):
        ward.parse_times("08:00, 25:00")


def test_a_dose_is_charted_once_at_its_time_and_not_before(stay, doctor):
    soon, later = clock(minutes=30), clock(hours=3)
    medicine = running_since(order(stay, doctor, times=f"{soon:%H:%M}, {later:%H:%M}"), 2)
    with pytest.raises(ValidationError, match="Too early"):
        ward.record_dose(medicine, status="given", due_at=later)
    with pytest.raises(ValidationError, match="not on the chart"):
        ward.record_dose(medicine, status="given", due_at=soon + timedelta(minutes=1))
    with pytest.raises(ValidationError, match="why it was not given"):
        ward.record_dose(medicine, status="refused", due_at=soon)
    dose = ward.record_dose(medicine, status="given", due_at=soon)
    with pytest.raises(ValidationError, match="already charted"):
        ward.record_dose(medicine, status="given", due_at=soon)
    # Struck out, with a reason, the box opens again and the mistake stays visible.
    ward.strike(dose, reason="Wrong patient")
    ward.record_dose(medicine, status="given", due_at=soon)
    with tenant_context(stay.tenant):
        assert MedicationDose.objects.count() == 2


def test_a_dose_given_early_stays_on_the_chart_when_the_order_is_stopped(stay, doctor):
    soon = clock(minutes=30)
    medicine = running_since(order(stay, doctor, times=f"{soon:%H:%M}"), 2)
    ward.record_dose(medicine, status="given", due_at=soon)
    ward.stop_medicine(medicine, reason="Rash")
    with tenant_context(stay.tenant):
        cells = ward.medicine_chart(stay, soon.date())[0]["cells"]
    assert [cell["state"] for cell in cells] == ["given"]


def test_when_needed_stops_at_the_most_the_doctor_allowed(stay, doctor):
    painkiller = order(stay, doctor, kind="prn", times="", max_per_day=2)
    ward.record_dose(painkiller, status="given")
    ward.record_dose(painkiller, status="given")
    with pytest.raises(ValidationError, match="2 times in 24 hours"):
        ward.record_dose(painkiller, status="given")


def test_an_allergy_stops_the_order_until_somebody_answers_for_it(tenant_a, stay, doctor, patient):
    from apps.patients.models import PatientAllergy

    with tenant_context(tenant_a):
        PatientAllergy.objects.create(tenant=tenant_a, patient=patient, substance="Ceftriaxone")
    with pytest.raises(ValidationError, match="Recorded allergy: Ceftriaxone"):
        order(stay, doctor)
    kept = order(stay, doctor, allergy_override="Tested negative 12 May, Dr Alam")
    assert "Tested negative" in kept.allergy_override


def test_the_round_lists_what_is_due_and_nothing_else(tenant_a, branch_a, stay, doctor, wards):
    due, far = clock(minutes=-10), clock(hours=4)
    running_since(order(stay, doctor, times=f"{due:%H:%M}, {far:%H:%M}"), 1)
    order(stay, doctor, written_as="Paracetamol", kind="prn", times="")
    with tenant_context(tenant_a):
        found = [cell["due_at"] for cell in ward.doses_due(branch=branch_a)]
        assert due in found and far not in found
        assert ward.doses_due(branch=branch_a, ward=wards["CW1"].room.ward) == []


def test_fluids_add_up_without_the_ones_struck_out(stay):
    ward.add_fluid(stay, kind="iv", millilitres=1000)
    ward.add_fluid(stay, kind="urine", millilitres=400)
    wrong = ward.add_fluid(stay, kind="oral", millilitres=5000)
    ward.strike(wrong, reason="Meant 500")
    with tenant_context(stay.tenant):
        assert ward.fluid_balance(stay)[0]["balance"] == 600


def test_there_is_one_diet_at_a_time(tenant_a, stay):
    from apps.ipd.models import DietKind

    first, second = DietKind.values[:2]
    ward.order_diet(stay, kind=first)
    ward.order_diet(stay, kind=second)
    with tenant_context(tenant_a):
        assert DietOrder.objects.get(admission=stay, ended_at__isnull=True).kind == second


def test_a_refusal_to_consent_is_kept(stay):
    form = ward.prepare_consent(stay, title="Appendicectomy", body="I agree to...")
    with pytest.raises(ValidationError, match="witness"):
        ward.answer_consent(form, signed_by_name="Karim")
    ward.answer_consent(form, signed_by_name="Karim", witness_name="Nurse Lipi", is_refused=True)
    with pytest.raises(ValidationError, match="already been answered"):
        ward.answer_consent(form, signed_by_name="Karim", witness_name="Nurse Lipi")


# ---------------------------------------------------------------------- leaving


def test_the_way_out_goes_in_order(tenant_a, stay, doctor, wards):
    with pytest.raises(ValidationError, match="Sign the discharge summary"):
        leaving.order_discharge(stay, outcome=Outcome.RECOVERED)
    with pytest.raises(ValidationError, match="order the discharge before"):
        billing.finalise_bill(stay)
    sign(stay, doctor)
    leaving.order_discharge(stay, outcome=Outcome.RECOVERED)
    with pytest.raises(ValidationError, match="has not been closed"):
        leaving.release_patient(stay)
    billing.finalise_bill(stay)
    with pytest.raises(ValidationError, match="not cleared"):
        leaving.release_patient(stay)
    with tenant_context(tenant_a):
        service = wards["GW1"].bed_type.service
        with pytest.raises(ValidationError, match="closed"):
            billing.add_charge(stay, service=service)
    billing.clear_bill(stay, note="Receipt 12")
    gone = leaving.release_patient(stay)
    assert gone.status == AdmissionStatus.DISCHARGED
    assert gone.gate_pass_number.startswith("GP")
    assert status(wards["GW1"]) == BedStatus.CLEANING


def test_reopening_a_bill_takes_back_the_clearance(stay, doctor):
    sign(stay, doctor)
    leaving.order_discharge(stay, outcome=Outcome.RECOVERED)
    number = billing.finalise_bill(stay).bill_number
    billing.clear_bill(stay, note="Receipt 12")
    billing.reopen_bill(stay)
    with pytest.raises(ValidationError, match="has not been closed"):
        leaving.release_patient(stay)
    again = billing.finalise_bill(stay)
    assert again.bill_number == number
    assert again.bill_cleared_at is None


def test_a_night_spent_after_the_bill_closed_is_not_free(tenant_a, stay, doctor):
    sign(stay, doctor)
    leaving.order_discharge(stay, outcome=Outcome.RECOVERED)
    billing.finalise_bill(stay)
    billing.clear_bill(stay, note="Receipt 12")
    with tenant_context(tenant_a):
        Admission.objects.filter(pk=stay.pk).update(bill_finalised_at=timezone.now() - timedelta(days=1))
    with pytest.raises(ValidationError, match="extra day"):
        leaving.release_patient(stay)


def test_somebody_who_walked_out_leaves_a_bill_and_no_gate_pass(stay, wards):
    with pytest.raises(ValidationError, match="what happened"):
        leaving.order_discharge(stay, outcome=Outcome.ABSCONDED)
    leaving.order_discharge(stay, outcome=Outcome.ABSCONDED, note="Bed empty at 6 a.m.")
    gone = leaving.release_patient(stay)
    assert gone.bill_number and not gone.gate_pass_number
    assert gone.bill_total == Decimal("1200.00")
    assert status(wards["GW1"]) == BedStatus.CLEANING


def test_a_signed_summary_is_frozen_once_they_have_it(stay, doctor):
    see_off(stay, doctor)
    with pytest.raises(ValidationError, match="no longer"):
        leaving.save_summary(stay, course="Something else")
    with pytest.raises(ValidationError, match="left with it"):
        leaving.unsign_summary(stay)


def test_the_draft_repeats_a_result_nobody_flagged(tenant_a, branch_a, stay, patient, admin_a):
    """ "Positive" has no range, so no flag. Saying "nothing out of range" would hide it."""
    from apps.lab import services as lab
    from apps.lab.models import LabParameter, LabSection, LabTest

    with tenant_context(tenant_a):
        section = LabSection.objects.create(tenant=tenant_a, name="Serology X", code="SERX")
        test = LabTest.objects.create(
            tenant=tenant_a, name="HBsAg", code="HBSX", section=section, specimen="blood", turnaround_hours=4
        )
        parameter = LabParameter.objects.create(
            tenant=tenant_a, test=test, name="HBsAg", kind="text", position=1
        )
        ordered = lab.place_order(tenant=tenant_a, patient=patient, branch=branch_a, tests=[test])
        lab.collect_sample(ordered, actor=admin_a)
        lab.enter_results(ordered, {parameter.pk: "Positive"}, actor=admin_a)
        assert "Positive" not in leaving.draft_from_record(stay)["investigations"], "not released yet"
        lab.verify(ordered, actor=admin_a)
        lab.release(ordered, actor=admin_a)
        assert "HBsAg Positive" in leaving.draft_from_record(stay)["investigations"]


def test_a_death_stops_everything_and_marks_the_record(stay, doctor, patient, admit):
    medicine = order(stay, doctor)
    with pytest.raises(ValidationError, match="death record first"):
        leaving.order_discharge(stay, outcome=Outcome.DIED)
    record = leaving.record_death(
        patient=patient,
        admission=stay,
        certified_by=doctor,
        died_at=timezone.now(),
        immediate_cause="Septic shock",
    )
    assert record.number.startswith("DC")
    for row in (stay, patient, medicine):
        row.refresh_from_db()
    assert (stay.status, stay.outcome) == (AdmissionStatus.LEAVING, Outcome.DIED)
    assert patient.is_deceased and patient.died_on == timezone.localdate()
    assert not medicine.is_running
    with pytest.raises(ValidationError, match="A death is recorded"):
        leaving.take_back_discharge(stay)
    billing.finalise_bill(stay)
    billing.clear_bill(stay, note="Waived, social welfare")
    leaving.release_patient(stay)
    with pytest.raises(ValidationError, match="deceased"):
        admit(patient, "GW2")


# --------------------------------------------------------------------- merging


def test_merging_two_records_brings_the_whole_history(tenant_a, branch_a, stay, patient):
    from apps.patients.services import merge_patients

    keep = make_patient(tenant_a, branch_a, "Rahima Khatun")
    merge_patients(keep=keep, merge=patient)
    with tenant_context(tenant_a):
        assert keep.admissions.get() == stay


def test_two_people_in_two_beds_are_not_one_person(tenant_a, branch_a, stay, patient, admit):
    from apps.patients.services import merge_patients

    other = make_patient(tenant_a, branch_a, "Rahima Khatun")
    admit(other, "GW2")
    with pytest.raises(ValueError, match="in a bed"):
        merge_patients(keep=other, merge=patient)


def test_nothing_that_points_at_a_patient_is_forgotten_in_a_merge():
    """The next phase to add a model with a patient on it meets this first."""
    from apps.patients.models import Patient
    from apps.patients.services import MERGE_RELATIONS, MERGE_STAYS

    found = {relation.get_accessor_name() for relation in Patient._meta.related_objects}
    assert found == {*MERGE_RELATIONS, *MERGE_STAYS}


# --------------------------------------------------------------------- screens

TABS = ("overview", "notes", "medicines", "charts", "care", "bill", "leaving")


def url(name, admission, *more):
    return reverse(f"ipd:{name}", args=[admission.pk, *more])


def test_every_screen_opens_for_an_administrator(client, admin_a, stay, doctor):
    client.force_login(admin_a)
    order(stay, doctor)
    ward.add_fluid(stay, kind="iv", millilitres=500)
    ward.add_round(stay, doctor=doctor, note="Better", plan="Continue")
    ward.add_vitals(stay, pulse=80)
    ward.add_vitals(stay, pulse=90, systolic=120, diastolic=80)
    for name in ("list", "board", "board_beds", "admit", "medicine_round", "death_register"):
        assert client.get(reverse(f"ipd:{name}")).status_code == 200, name
    table = client.get(reverse("ipd:data"), {"draw": 1, "length": 10, "status": "in_house"})
    assert table.json()["data"]
    for tab in TABS:
        assert client.get(url("detail", stay), {"tab": tab}).status_code == 200, tab
    for name in ("summary", "bill_print", "death_add"):
        assert client.get(url(name, stay)).status_code == 200, name


def test_admitting_through_the_form(client, tenant_a, branch_a, admin_a, patient, doctor, wards):
    client.force_login(admin_a)
    page = client.get(reverse("ipd:admit"), {"patient": patient.pk, "bed": wards["CW1"].pk})
    assert patient.full_name in page.content.decode()
    data = {
        "patient": patient.pk,
        "branch": branch_a.pk,
        "bed": wards["CW1"].pk,
        "consultant": doctor.pk,
        "source": "direct",
        "reason": "Fever",
    }
    response = client.post(reverse("ipd:admit"), data)
    with tenant_context(tenant_a):
        admission = Admission.objects.get()
        assert response.url == admission.get_absolute_url()
    again = client.post(reverse("ipd:admit"), {**data, "bed": wards["CW2"].pk})
    assert "already admitted" in again.content.decode()


def test_a_refused_form_gives_back_what_was_typed(client, admin_a, stay, doctor):
    client.force_login(admin_a)
    response = client.post(
        url("medicine_add", stay),
        {
            "written_as": "Ceftriaxone",
            "dose": "1 g",
            "route": "iv",
            "kind": "regular",
            "times": "soon",
            "doctor": doctor.pk,
        },
    )
    page = response.content.decode()
    assert response.status_code == 400
    assert 'value="Ceftriaxone"' in page
    assert "is not a time" in page


def test_the_way_out_through_the_screens(client, admin_a, stay, doctor):
    client.force_login(admin_a)
    client.post(
        url("summary", stay),
        {
            "final_diagnosis": "Enteric fever",
            "med_written_as": ["Azithromycin 500", ""],
            "med_dose": ["1 tablet", ""],
            "med_frequency": ["1+0+0", ""],
            "med_duration": ["7 days", ""],
            "med_instructions": ["", ""],
            "sign": "1",
        },
    )
    assert "Azithromycin 500" in client.get(url("summary_print", stay)).content.decode()
    client.post(url("discharge", stay), {"outcome": "recovered"})
    client.post(url("bill_finalise", stay))
    client.post(url("bill_clear", stay), {"note": "Receipt 12"})
    client.post(url("release", stay))
    stay.refresh_from_db()
    assert stay.status == AdmissionStatus.DISCHARGED
    for name in ("gate_pass", "bill_print"):
        assert client.get(url(name, stay)).status_code == 200
    for tab in TABS:
        assert client.get(url("detail", stay), {"tab": tab}).status_code == 200, tab


def test_a_summary_row_that_arrives_broken_saves_nothing(client, tenant_a, admin_a, stay, doctor):
    from apps.ipd.models import DischargeSummary

    client.force_login(admin_a)
    client.post(
        url("summary", stay),
        {"final_diagnosis": "X", "med_written_as": ["A", "B"], "med_dose": ["1"]},
    )
    with tenant_context(tenant_a):
        assert not DischargeSummary.objects.exists()


def test_a_death_through_the_screens(client, tenant_a, admin_a, patient, admit, doctor):
    client.force_login(admin_a)
    stay = admit(patient, days_ago=1)
    response = client.post(
        url("death_add", stay),
        {
            "died_at": f"{timezone.localtime():%Y-%m-%dT%H:%M}",
            "immediate_cause": "Septic shock",
            "certified_by": doctor.pk,
        },
    )
    assert response.status_code == 302
    with tenant_context(tenant_a):
        record = DeathRecord.objects.get()
    detail = reverse("ipd:death_detail", args=[record.pk])
    client.post(detail, {"handed_to": "Karim", "relation": "Son"})
    assert "Karim" in client.get(detail).content.decode()
    assert "Septic shock" in client.get(reverse("ipd:death_print", args=[record.pk])).content.decode()
    assert client.get(reverse("ipd:death_data"), {"draw": 1, "length": 10}).json()["data"]


def test_a_signed_consent_is_stored_as_what_it_is_and_kept_behind_the_desk(
    client, tenant_a, admin_a, stay, signed_in_as
):
    from PIL import Image

    client.force_login(admin_a)
    client.post(url("consent_add", stay), {"title": "Blood", "body": "I agree"})
    with tenant_context(tenant_a):
        form = ConsentForm.objects.get()
    assert client.get(url("consent_print", stay, form.pk)).status_code == 200
    answer = {"signed_by_name": "Karim", "witness_name": "Lipi"}
    fake = SimpleUploadedFile("scan.jpg", b"<script>alert(1)</script>", "image/jpeg")
    client.post(url("consent_answer", stay, form.pk), {**answer, "scan": fake})
    form.refresh_from_db()
    assert form.signed_at is None
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, "PNG")
    real = SimpleUploadedFile("scan.html", buffer.getvalue())
    client.post(url("consent_answer", stay, form.pk), {**answer, "scan": real})
    scan = url("consent_scan", stay, form.pk)
    assert client.get(scan)["Content-Type"] == "image/png"
    assert signed_in_as("Accountant").get(scan).status_code == 403


# ------------------------------------------------------------------- the people

#: Which parts of the file each standard role is shown.
SEES = {
    "Doctor": {"overview", "notes", "medicines", "charts", "care", "leaving"},
    "Nurse": {"overview", "notes", "medicines", "charts", "care", "leaving"},
    "Receptionist": {"overview", "leaving"},
    "Accountant": {"overview", "bill", "leaving"},
}


@pytest.mark.parametrize("role", SEES)
def test_each_role_sees_its_own_part_of_the_file(signed_in_as, stay, role):
    browser = signed_in_as(role)
    for tab in TABS:
        expected = 200 if tab in SEES[role] else 403
        assert browser.get(url("detail", stay), {"tab": tab}).status_code == expected, tab


def test_the_signatures_belong_to_different_people(signed_in_as, stay, doctor):
    sign(stay, doctor)
    steps = [
        ("Doctor", "discharge", {"outcome": "recovered"}),
        ("Accountant", "bill_finalise", {}),
        ("Accountant", "bill_clear", {"note": "Receipt 12"}),
        ("Receptionist", "release", {}),
    ]
    for owner, step, data in steps:
        for other in {"Doctor", "Nurse", "Accountant", "Receptionist"} - {owner}:
            assert signed_in_as(other).post(url(step, stay), data).status_code == 403, (other, step)
        signed_in_as(owner).post(url(step, stay), data)
    stay.refresh_from_db()
    assert stay.status == AdmissionStatus.DISCHARGED


def test_a_nurse_gives_medicine_and_does_not_order_it(signed_in_as, stay, doctor):
    stat = order(stay, doctor, kind="stat", times="")
    nurse = signed_in_as("Nurse")
    assert nurse.post(url("medicine_add", stay), {}).status_code == 403
    response = nurse.post(
        url("dose", stay, stat.pk),
        {"status": "given", "due_at": stat.started_at.isoformat(), "next": "https://evil.test/"},
    )
    assert response.url.startswith("/ipd/"), "a form field sent somebody to another site"
    with tenant_context(stay.tenant):
        assert MedicationDose.objects.get().recorded_by.full_name == "Nurse"


def test_a_nurse_runs_the_beds_without_owning_the_list_of_them(signed_in_as, stay, wards):
    nurse = signed_in_as("Nurse")
    services.transfer(stay, bed=wards["CW1"], reason="Cabin")
    bed = reverse("ipd:bed_action", args=[wards["GW1"].pk])
    nurse.post(bed, {"action": "clean"})
    assert status(wards["GW1"]) == BedStatus.VACANT
    nurse.post(bed, {"action": "reserve", "held_for": "Mr Rahman", "hours": 4})
    assert "Mr Rahman" in nurse.get(reverse("ipd:board")).content.decode()
    assert signed_in_as("Accountant").post(bed, {"action": "release"}).status_code == 403


def test_one_hospital_never_sees_anothers_inpatients(client, admin_b, stay):
    client.force_login(admin_b)
    for name in ("detail", "bill_print", "summary"):
        assert client.get(url(name, stay)).status_code == 404, name
    assert "Rahima" not in client.get(reverse("ipd:board")).content.decode()


def test_the_menu_marks_the_page_you_are_on(client, admin_a, stay):
    client.force_login(admin_a)
    page = client.get(reverse("ipd:board")).content.decode()
    assert page.count('aria-current="page"') == 1
    current = page.split('aria-current="page"')[0].rsplit("<a ", 1)[1]
    assert reverse("ipd:board") in current


def test_a_death_does_not_claim_a_signed_summary(client, admin_a, stay, doctor, patient):
    leaving.record_death(
        patient=patient,
        admission=stay,
        certified_by=doctor,
        died_at=timezone.now(),
        immediate_cause="Septic shock",
    )
    client.force_login(admin_a)
    page = client.get(reverse("ipd:detail", kwargs={"pk": stay.pk}), {"tab": "leaving"}).content.decode()
    assert "Death recorded" in page
    assert "Summary signed" not in page


def test_the_round_shows_allergies_beside_the_medicine(client, admin_a, stay, doctor, patient):
    from apps.patients.models import PatientAllergy

    with tenant_context(patient.tenant):
        PatientAllergy.objects.create(tenant=patient.tenant, patient=patient, substance="Penicillin")
    running_since(order(stay, doctor, times=f"{clock():%H:%M}"), days=1)
    client.force_login(admin_a)
    page = client.get(reverse("ipd:medicine_round")).content.decode()
    assert patient.full_name in page
    assert "Penicillin" in page


def test_a_medicine_from_the_list_can_be_ordered_and_is_checked_against_allergies(
    client, admin_a, tenant_a, stay, doctor, patient
):
    """Every earlier test typed the name by hand, and choosing one from the list crashed."""
    from apps.masters.models import Medicine
    from apps.patients.models import PatientAllergy

    with tenant_context(tenant_a):
        safe = Medicine.objects.create(tenant=tenant_a, brand_name="Napa", generic_name="Paracetamol")
        unsafe = Medicine.objects.create(tenant=tenant_a, brand_name="Moxacil", generic_name="Amoxicillin")
        PatientAllergy.objects.create(tenant=tenant_a, patient=patient, substance="amoxicillin")
    client.force_login(admin_a)
    line = {"dose": "1 tablet", "route": "oral", "kind": "regular", "times": "08:00", "doctor": doctor.pk}
    assert client.post(url("medicine_add", stay), {**line, "medicine": safe.pk}).status_code == 302
    refused = client.post(url("medicine_add", stay), {**line, "medicine": unsafe.pk})
    assert refused.status_code == 400
    assert "Recorded allergy" in refused.content.decode()
