"""Donors, testing, stock, cross-matching and what a patient is given."""

from datetime import date, timedelta
from decimal import Decimal as D

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

import pytest

from apps.billing import charges
from apps.bloodbank import bank
from apps.bloodbank.models import (
    BloodComponent,
    BloodIssue,
    BloodUnit,
    Camp,
    CrossMatch,
    Donation,
    Donor,
    UnitStatus,
)
from apps.core.tenancy import tenant_context
from apps.ipd.billing import post_charges

from .test_ipd import admit, doctor, make_patient, patient, signed_in_as, stay, wards  # noqa: F401

pytestmark = pytest.mark.django_db

CLEAN = dict.fromkeys(("hiv", "hbsag", "hcv", "syphilis", "malaria"), "clear")


@pytest.fixture
def lab(tenant_a, branch_a, admin_a, patient):  # noqa: F811
    with tenant_context(tenant_a):
        bank.ensure_default_components(tenant_a)

        class Bank:
            tenant, branch, boss, who = tenant_a, branch_a, admin_a, patient
            cells = BloodComponent.objects.get(code="PRBC")
            plasma = BloodComponent.objects.get(code="FFP")
            whole = BloodComponent.objects.get(code="WB")

            @staticmethod
            def donor(name="Kamal", years=30, **extra):
                extra = {"gender": "male", "phone": f"017{Donor.objects.count():08}", **extra}
                born = timezone.localdate() - timedelta(days=365 * years + 30)
                return bank.register_donor(
                    Donor(tenant=tenant_a, full_name=name, date_of_birth=born, **extra), actor=admin_a
                )

            @staticmethod
            def give(donor=None, **extra):
                extra = {"weight": D("60"), "haemoglobin": D("14"), **extra}
                return bank.take_donation(donor or Bank.donor(), branch=branch_a, actor=admin_a, **extra)

            @staticmethod
            def unit(group="O+", component=None, days=30, **extra):
                component = component or Bank.cells
                today = timezone.localdate()
                return bank.receive_unit(
                    BloodUnit(
                        tenant=tenant_a,
                        component=component,
                        blood_group=group,
                        volume=250,
                        came_from="Red Crescent",
                        collected_on=today,
                        expires_on=today + timedelta(days=days),
                        **extra,
                    ),
                    branch=branch_a,
                    actor=admin_a,
                )

            @staticmethod
            def ask(units=1, component=None, **extra):
                return bank.ask(
                    patient=extra.pop("who", patient),
                    branch=branch_a,
                    component=component or Bank.cells,
                    units=units,
                    reason="Bleeding",
                    actor=admin_a,
                    **extra,
                )

            @staticmethod
            def matched(group="O+", **extra):
                """A request with one unit tested and held for it."""
                request = Bank.ask(**extra)
                bank.record_group(request, blood_group=group)
                match = bank.cross_match(request, unit=Bank.unit(group), compatible=True)
                return request, match

        yield Bank


# ----------------------------------------------------------------- compatibility


@pytest.mark.parametrize(
    ("kind", "unit", "who", "fits"),
    [
        ("cells", "O-", "AB+", True),
        ("cells", "O+", "O-", False),
        ("cells", "A+", "O+", False),
        ("cells", "A-", "AB+", True),
        ("plasma", "AB+", "O-", True),
        ("plasma", "O+", "A+", False),
        ("plasma", "A+", "O+", True),
        ("whole", "A+", "A+", True),
        ("whole", "O+", "A+", False),
        ("cells", "O-", "unknown", False),
    ],
)
def test_which_blood_goes_to_whom(kind, unit, who, fits):
    assert bank.may_receive(kind, unit, who) is fits


# ----------------------------------------------------------------------- donors


def test_the_same_donor_is_not_entered_twice(lab):
    first = lab.donor(phone="01700000001")
    with pytest.raises(ValidationError, match="already has that phone"):
        lab.donor("Kamal again", phone="01700000001")
    assert first.number


@pytest.mark.parametrize(
    "extra", [{"weight": D("40")}, {"haemoglobin": D("10")}], ids=["too light", "too little iron"]
)
def test_a_donor_who_is_not_fit_is_turned_away(lab, extra):
    with pytest.raises(ValidationError):
        lab.give(**extra)
    assert not Donation.objects.exists()


def test_a_donor_has_to_wait_between_donations_and_keep_to_the_ages(lab):
    who = lab.donor()
    lab.give(who)
    with pytest.raises(ValidationError):
        lab.give(who)
    with pytest.raises(ValidationError, match="years old"):
        lab.give(lab.donor("Young", years=16))


# ---------------------------------------------------------------- from bag to unit


def test_nothing_is_on_the_shelf_until_the_tests_are_back(lab):
    donation = lab.give()
    bank.separate(donation, parts=[(lab.cells, 250), (lab.plasma, 200)])
    assert donation.units.count() == 2 and not BloodUnit.objects.available().exists()
    bank.screen(donation, blood_group="B+", **CLEAN)
    units = BloodUnit.objects.available()
    assert {unit.blood_group for unit in units} == {"B+"} and units.count() == 2
    assert Donor.objects.get().blood_group == "B+"


def test_one_reactive_test_throws_the_bag_away_and_stops_the_donor(lab):
    donation = lab.give()
    bank.separate(donation, parts=[(lab.cells, 250)])
    bank.screen(donation, blood_group="B+", **{**CLEAN, "hbsag": "reactive"})
    assert donation.units.get().status == UnitStatus.DISCARDED
    who = Donor.objects.get()
    assert who.never_again
    with pytest.raises(ValidationError, match="cannot be lifted"):
        bank.allow_again(who, reason="They asked")


def test_a_bag_cannot_be_split_into_more_than_was_in_it(lab):
    with pytest.raises(ValidationError):
        bank.separate(lab.give(), parts=[(lab.cells, 400), (lab.plasma, 400)])


def test_expired_blood_is_found_and_thrown_out(lab):
    unit = lab.unit()
    BloodUnit.objects.filter(pk=unit.pk).update(expires_on=timezone.localdate() - timedelta(days=1))
    assert not BloodUnit.objects.available().exists()
    assert bank.discard_expired(lab.tenant) == 1
    assert bank.discard_expired(lab.tenant) == 0


def test_the_shortage_alert_is_what_is_missing_from_the_minimum(lab):
    lab.unit("O+")
    bank.set_minimums(lab.tenant, {(lab.cells.pk, "O+"): 3, (lab.cells.pk, "A+"): 0})
    (row,) = bank.shortages()
    assert (row["group"], row["have"], row["short"]) == ("O+", 1, 2)
    bank.set_minimums(lab.tenant, {(lab.cells.pk, "O+"): 0})
    assert bank.shortages() == []


# ----------------------------------------------------------- matching and issuing


def test_red_cells_need_a_group_and_then_a_match(lab):
    request, unit = lab.ask(), lab.unit()
    with pytest.raises(ValidationError, match="Test the patient's group"):
        bank.cross_match(request, unit=unit, compatible=True)
    bank.record_group(request, blood_group="O+")
    with pytest.raises(ValidationError, match="Only an emergency"):
        bank.issue(request, unit=unit, taken_by="Sister Rina")
    match = bank.cross_match(request, unit=unit, compatible=True)
    assert BloodUnit.objects.get().status == UnitStatus.HELD
    given = bank.issue(request, match=match, taken_by="Sister Rina")
    request.refresh_from_db()
    assert request.status == "done" and given.unit.blood_group == "O+"
    assert BloodUnit.objects.get().status == UnitStatus.ISSUED


def test_a_sample_that_disagrees_with_the_record_stops_everything(lab):
    lab.who.blood_group = "A+"
    lab.who.save()
    with pytest.raises(ValidationError):
        bank.record_group(lab.ask(), blood_group="B+")


def test_a_unit_that_did_not_match_is_not_offered_again(lab):
    request, unit = lab.ask(), lab.unit()
    bank.record_group(request, blood_group="O+")
    bank.cross_match(request, unit=unit, compatible=False)
    assert bank.suitable_units(request) == []
    assert BloodUnit.objects.available().count() == 1


def test_a_unit_held_for_one_patient_is_not_given_to_another(lab):
    _request, match = lab.matched()
    other = lab.ask(who=make_patient(lab.tenant, lab.branch, "Salma", years=20))
    bank.record_group(other, blood_group="O+")
    with pytest.raises(ValidationError, match="no longer on the shelf"):
        bank.cross_match(other, unit=match.unit, compatible=True)
    with pytest.raises(ValidationError, match="not being held for this patient"):
        bank.issue(other, match=match, taken_by="Sister")


def test_an_old_match_is_let_go_and_cannot_be_issued(lab):
    request, match = lab.matched()
    CrossMatch.objects.update(tested_at=timezone.now() - timedelta(days=5))
    match.refresh_from_db()
    with pytest.raises(ValidationError, match="Match it again"):
        bank.issue(request, match=match, taken_by="Sister")
    assert bank.release_stale(lab.tenant) == 1
    assert BloodUnit.objects.available().count() == 1


def test_an_emergency_gets_o_negative_with_the_reason_written_down(lab):
    request = lab.ask(urgency="emergency")
    wrong, right = lab.unit("A+"), lab.unit("O-")
    with pytest.raises(ValidationError, match="could not wait"):
        bank.issue(request, unit=right, taken_by="Sister")
    with pytest.raises(ValidationError, match="cannot be given"):
        bank.issue(request, unit=wrong, taken_by="Sister", unmatched_reason="Bleeding out, Dr Alam")
    given = bank.issue(request, unit=right, taken_by="Sister", unmatched_reason="Bleeding out, Dr Alam")
    assert given.unmatched_reason


def test_blood_brought_back_warm_is_thrown_away_and_asked_for_again(lab):
    request, match = lab.matched()
    given = bank.issue(request, match=match, taken_by="Sister")
    bank.bring_back(given, reason="Not needed", kept_cold=False)
    request.refresh_from_db()
    assert BloodUnit.objects.get().status == UnitStatus.DISCARDED and request.status == "waiting"
    with pytest.raises(ValidationError, match="already"):
        bank.bring_back(given, reason="Again")


def test_blood_that_stayed_cold_goes_back_on_the_shelf(lab):
    request, match = lab.matched()
    given = bank.issue(request, match=match, taken_by="Sister")
    bank.bring_back(given, reason="Not needed", kept_cold=True)
    assert BloodUnit.objects.available().count() == 1
    late = bank.issue(
        request, match=bank.cross_match(request, unit=BloodUnit.objects.get(), compatible=True), taken_by="S"
    )
    BloodIssue.objects.filter(pk=late.pk).update(issued_at=timezone.now() - timedelta(hours=3))
    with pytest.raises(ValidationError, match="cannot go back"):
        bank.bring_back(late, reason="Not needed", kept_cold=True)


def test_after_a_reaction_the_unit_cannot_be_called_unused(lab):
    request, match = lab.matched()
    given = bank.issue(request, match=match, taken_by="Sister")
    bank.report_reaction(given, reaction="Fever and rigors")
    with pytest.raises(ValidationError, match="reaction"):
        bank.bring_back(given, reason="Not used", kept_cold=True)


# ----------------------------------------------------------------------- charges


def test_the_counter_charges_for_blood_until_it_is_brought_back(lab):
    BloodComponent.objects.filter(pk=lab.cells.pk).update(charge=D("1500"))
    request, match = lab.matched()
    given = bank.issue(request, match=match, taken_by="Sister")
    (charge,) = charges.unbilled_for(lab.who)
    assert (charge.unit_price, charge.kind) == (D("1500"), "blood")
    bank.bring_back(given, reason="Not needed")
    assert charges.unbilled_for(lab.who) == []


def test_a_stay_pays_for_its_own_blood(lab, stay):  # noqa: F811
    BloodComponent.objects.filter(pk=lab.cells.pk).update(charge=D("1500"))
    request, match = lab.matched()
    assert request.admission_id == stay.pk
    given = bank.issue(request, match=match, taken_by="Sister")
    post_charges(stay)
    assert stay.charges.filter(source_key=f"blood:{given.pk}").count() == 1
    assert charges.unbilled_for(lab.who) == []
    bank.bring_back(given, reason="Not needed")
    post_charges(stay)
    assert not stay.charges.filter(source_key=f"blood:{given.pk}", voided_at__isnull=True).exists()


# ------------------------------------------------------------------------- pages


def test_the_whole_round_through_the_screens(lab, signed_in_as, branch_a):  # noqa: F811
    client = signed_in_as("Doctor")
    reply = client.post(
        reverse("bloodbank:request_add"),
        {
            "patient": lab.who.pk,
            "component": lab.cells.pk,
            "units": 1,
            "urgency": "routine",
            "reason": "Low haemoglobin",
        },
    )
    assert reply.status_code == 302, reply.context["form"].errors
    page = reply.url
    assert client.get(page).status_code == 200
    assert client.post(page, {"action": "group", "group-blood_group": "O+"}).status_code == 403
    client = signed_in_as("Blood Bank Officer")
    unit = lab.unit()
    assert b"O+" in client.get(page).content
    html = client.get(page).content.decode()
    assert "group" in html
    for url in ("home", "donors", "donor_add", "camps", "camp_add", "donations", "units", "receive"):
        assert client.get(reverse(f"bloodbank:{url}")).status_code == 200, url
    for url in ("minimums", "requests", "issues"):
        assert client.get(reverse(f"bloodbank:{url}")).status_code == 200, url
    for url in ("donors", "camps", "donations", "units", "requests", "issues"):
        assert client.get(reverse(f"bloodbank:{url}_data")).status_code == 200, url
    assert client.get(reverse("bloodbank:unit", args=[unit.pk])).status_code == 200


def test_detail_pages_open(lab, signed_in_as):  # noqa: F811
    client = signed_in_as("Blood Bank Officer")
    who = lab.donor()
    camp = Camp.objects.create(
        tenant=lab.tenant, branch=lab.branch, name="Campus", place="TSC", on_date=date.today()
    )
    donation = lab.give(who, camp=camp)
    request, match = lab.matched()
    given = bank.issue(request, match=match, taken_by="Sister")
    for name, pk in (
        ("donor", who.pk),
        ("donor_edit", who.pk),
        ("camp", camp.pk),
        ("camp_edit", camp.pk),
        ("donation", donation.pk),
        ("request", request.pk),
        ("issue", given.pk),
        ("issue_print", given.pk),
    ):
        assert client.get(reverse(f"bloodbank:{name}", args=[pk])).status_code == 200, name
    bank.separate(donation, parts=[(lab.cells, 250)])
    for name, pk in (("labels", donation.pk), ("issue_print", given.pk)):
        page = client.get(reverse(f"bloodbank:{name}", args=[pk])).content.decode()
        assert "<svg" in page and "&lt;svg" not in page, name


def test_another_hospital_sees_none_of_it(lab, client, admin_b):
    unit, who = lab.unit(), lab.donor()
    client.force_login(admin_b)
    assert client.get(reverse("bloodbank:unit", args=[unit.pk])).status_code == 404
    assert client.get(reverse("bloodbank:donor", args=[who.pk])).status_code == 404
    assert client.get(reverse("bloodbank:units_data")).json()["recordsTotal"] == 0
