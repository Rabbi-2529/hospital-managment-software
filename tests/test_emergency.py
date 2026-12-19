"""Emergency: arriving without a name, triage, the police file, and leaving."""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

import pytest

from apps.core.tenancy import tenant_context
from apps.emergency import services
from apps.emergency.models import Disposition, EmergencyVisit, MedicoLegalCase
from apps.ipd.models import Admission, DeathRecord
from apps.patients.models import Patient

from .test_ipd import admit, doctor, make_patient, patient, signed_in_as, stay, wards  # noqa: F401

pytestmark = pytest.mark.django_db


def test_taking_the_medico_legal_mark_off_says_who_did_it(arrive, user_a):
    visit = arrive(is_mlc=True)
    services.set_mlc(visit, is_mlc=False, actor=user_a)
    services.set_mlc(visit, is_mlc=False, actor=user_a)
    note = visit.notes.get()
    assert (note.note, note.written_by) == ("Marked not medico-legal.", user_a)


@pytest.fixture
def arrive(tenant_a, branch_a):
    with tenant_context(tenant_a):

        def _arrive(**extra):
            extra.setdefault("complaint", "Fell off a motorbike")
            if "patient" not in extra:
                extra.setdefault("gender", "male")
            return services.arrive(tenant=tenant_a, branch=branch_a, **extra)

        yield _arrive


def case_fields(**extra):
    return {"kind": "road", "account": "Hit by a bus", "injuries": "Cut, 4 cm, left arm", **extra}


# --------------------------------------------------------------------- arriving


def test_nobody_needs_a_name_to_be_treated(arrive):
    first, second = arrive(), arrive()
    assert first.patient.full_name == f"Unknown man {first.number}"
    assert first.patient.full_name != second.patient.full_name
    assert first.patient.is_provisional and first.patient.mrn
    assert arrive(full_name="Jamal", age_years=40).patient.age_years == 40


def test_what_is_wrong_and_a_sex_are_the_least(arrive):
    with pytest.raises(ValidationError, match="what is wrong"):
        arrive(complaint=" ")
    with pytest.raises(ValidationError, match="male, female"):
        arrive(gender="")
    assert not Patient.objects.exists()


def test_the_same_person_is_not_put_on_the_board_twice(arrive, patient, admit):  # noqa: F811
    visit = arrive(patient=patient)
    assert not visit.patient.is_provisional
    with pytest.raises(ValidationError, match=visit.number):
        arrive(patient=patient)
    other = make_patient(visit.tenant, visit.branch, name="In a bed")
    admit(other)
    with pytest.raises(ValidationError, match="inpatient"):
        arrive(patient=other)


def test_completing_the_form_makes_the_record_whole(arrive, client, admin_a):
    person = arrive().patient
    client.force_login(admin_a)
    page = client.get(reverse("patients:detail", args=[person.pk]))
    assert b"Details incomplete" in page.content
    form = client.get(reverse("patients:edit", args=[person.pk])).context["form"]
    data = {name: form[name].value() or "" for name in form.fields if name not in ("photo", "photo_data")}
    data.update(full_name="Jamal Uddin", age_years="35", date_of_birth="", age_months="")
    assert client.post(reverse("patients:edit", args=[person.pk]), data).status_code == 302
    person.refresh_from_db()
    assert (person.full_name, person.is_provisional) == ("Jamal Uddin", False)


# ----------------------------------------------------------------------- triage


def test_triage_is_a_history(arrive, user_a):
    visit = arrive(level=4)
    with pytest.raises(ValidationError, match="what changed"):
        services.triage(visit, level=1)
    services.triage(visit, level=1, reason="Stopped breathing", actor=user_a)
    visit.refresh_from_db()
    assert visit.level == 1
    assert [t.level for t in visit.triages.all()] == [1, 4]
    with pytest.raises(ValidationError, match="1 to 5"):
        services.triage(visit, level=6)


def test_the_board_puts_the_untriaged_then_the_sickest_first(arrive, branch_a, doctor):  # noqa: F811
    ages = {"mild": (5, 300), "grave": (2, 5), "old": (3, 60), "new": (3, 10), "unknown": (None, 1)}
    for name, (level, minutes) in ages.items():
        visit = arrive(full_name=f"The {name}", level=level)
        then = timezone.now() - timedelta(minutes=minutes)
        EmergencyVisit.objects.filter(pk=visit.pk).update(arrived_at=then)
    board = services.board(branch_a)
    assert [v.patient.full_name[4:] for v in board["visits"]] == ["unknown", "grave", "old", "new", "mild"]
    # Level 5 may wait two hours, level 3 half an hour, level 2 ten minutes.
    assert {v.patient.full_name[4:] for v in board["visits"] if v.is_overdue} == {"mild", "old"}
    assert (board["untriaged"], board["waiting"], board["overdue"]) == (1, 4, 2)
    services.see(board["visits"][2], doctor=doctor)
    board = services.board(branch_a)
    assert (board["overdue"], board["with_doctor"]) == (1, 1)


def test_the_first_doctor_stops_the_clock(arrive, doctor):  # noqa: F811
    visit = services.see(arrive(), doctor=doctor)
    first = visit.seen_at
    assert services.see(visit, doctor=doctor).seen_at == first


# ---------------------------------------------------------------------- leaving


def test_how_somebody_can_leave(arrive, doctor):  # noqa: F811
    visit = arrive(level=3)
    with pytest.raises(ValidationError, match="No doctor has seen"):
        services.leave(visit, disposition="discharged")
    with pytest.raises(ValidationError, match="admission form"):
        services.leave(visit, disposition="admitted")
    services.see(visit, doctor=doctor)
    with pytest.raises(ValidationError, match="A doctor has seen"):
        services.leave(visit, disposition="unseen")
    with pytest.raises(ValidationError, match="where they are going"):
        services.leave(visit, disposition="referred")
    services.leave(visit, disposition="discharged", note="Come back if it bleeds")
    with pytest.raises(ValidationError, match="already left"):
        services.add_note(EmergencyVisit.objects.get(), note="One more thing")
    assert services.leave(arrive(), disposition="unseen").disposition == Disposition.UNSEEN


def test_a_medico_legal_patient_does_not_leave_before_the_case_is_written(arrive, doctor):  # noqa: F811
    visit = arrive(is_mlc=True)
    services.see(visit, doctor=doctor)
    with pytest.raises(ValidationError, match="Write the case"):
        services.leave(visit, disposition="discharged")
    case = services.save_case(visit, **case_fields())
    assert case.number.startswith("MLC")
    with pytest.raises(ValidationError, match="un-made"):
        services.set_mlc(visit, is_mlc=False)
    services.leave(visit, disposition="discharged")


def test_the_medical_part_locks_and_the_police_part_does_not(arrive, doctor):  # noqa: F811
    visit = arrive()
    case = services.save_case(visit, **case_fields())
    visit.refresh_from_db()
    assert visit.is_mlc, "writing a case makes it one"
    with pytest.raises(ValidationError, match="opinion"):
        services.sign_case(case, doctor=doctor)
    services.save_case(visit, opinion="Simple, blunt force")
    with pytest.raises(ValidationError, match="Only a doctor"):
        services.sign_case(case, doctor=None)
    services.sign_case(case, doctor=doctor)
    services.save_case(visit, injuries="None at all", police_station="Savar", diary_no="GD 212")
    case.refresh_from_db()
    assert case.injuries.startswith("Cut") and case.diary_no == "GD 212"
    with pytest.raises(ValidationError, match="not come yet"):
        services.save_case(visit, informed_at=timezone.now() + timedelta(hours=1))


def test_brought_dead_is_registered_with_the_hospital(arrive, doctor):  # noqa: F811
    visit = arrive(full_name="Jamal")
    when = timezone.now() - timedelta(hours=2)
    death = {"certified_by": doctor, "died_at": when, "immediate_cause": "Head injury"}
    with pytest.raises(ValidationError, match="brought dead"):
        services.record_visit_death(visit, **death)
    record = services.record_visit_death(visit, brought_dead=True, **death)
    visit.refresh_from_db()
    assert record.admission is None and visit.disposition == Disposition.BROUGHT_DEAD
    assert Patient.objects.get(pk=visit.patient_id).is_deceased
    with pytest.raises(ValidationError, match="deceased"):
        services.arrive(tenant=visit.tenant, branch=visit.branch, patient=record.patient, complaint="x")


# ---------------------------------------------------------------------- screens


def test_from_the_door_to_a_bed(arrive, branch_a, wards, doctor, signed_in_as):  # noqa: F811
    client = signed_in_as("Receptionist")
    response = client.post(
        reverse("emergency:add"),
        {
            "complaint": "Chest pain",
            "gender": "male",
            "arrival": "ambulance",
            "ambulance_no": "7",
            "level": "1",
        },
    )
    visit = EmergencyVisit.objects.get()
    page = reverse("emergency:detail", args=[visit.pk])
    assert response.url == page
    assert visit.level is None, "reception cannot triage"

    client = signed_in_as("Nurse")
    assert b"Triage now" in client.get(reverse("emergency:board")).content
    client.post(reverse("emergency:triage", args=[visit.pk]), {"level": "2"})
    client.post(reverse("emergency:vitals", args=[visit.pk]), {"pulse": "120"})
    client.post(reverse("emergency:note", args=[visit.pk]), {"note": "Aspirin 300 mg given"})
    client.post(reverse("emergency:place", args=[visit.pk]), {"place": "Resus"})
    client.post(reverse("emergency:see", args=[visit.pk]), {"doctor": doctor.pk})
    content = client.get(page).content.decode()
    for words in ("2 Very urgent", "Aspirin 300 mg given", "Resus", "120", doctor.display_name):
        assert words in content

    client = signed_in_as("Doctor")
    form = client.get(f"{reverse('ipd:admit')}?emergency={visit.pk}")
    assert form.context["form"]["patient"].value() == visit.patient_id
    assert visit.number in form.content.decode()
    response = client.post(
        reverse("ipd:admit"),
        {
            "emergency": visit.pk,
            "patient": visit.patient_id,
            "branch": branch_a.pk,
            "bed": wards["GW1"].pk,
            "consultant": doctor.pk,
            "source": "emergency",
            "reason": "Chest pain",
        },
    )
    admission = Admission.objects.get()
    assert response.url == reverse("ipd:detail", args=[admission.pk])
    visit.refresh_from_db()
    assert (visit.disposition, visit.admission) == (Disposition.ADMITTED, admission)
    assert visit not in EmergencyVisit.objects.here()


def test_a_doctor_opens_the_clinical_note_from_the_visit(arrive, doctor, client, admin_a):  # noqa: F811
    visit = arrive()
    client.force_login(admin_a)
    response = client.post(reverse("emergency:see", args=[visit.pk]), {"write": "1"})
    visit.refresh_from_db()
    assert response.url == reverse("emr:edit", args=[visit.consultation_id])
    assert (visit.doctor, visit.consultation.kind) == (doctor, "emergency")
    assert visit.consultation.chief_complaint == "Fell off a motorbike"


def test_the_case_screen_signs_and_prints(arrive, doctor, client, admin_a):  # noqa: F811
    visit = arrive(is_mlc=True)
    client.force_login(admin_a)
    url = reverse("emergency:case", args=[visit.pk])
    assert visit.patient.full_name in client.get(reverse("emergency:cases")).content.decode()
    refused = client.post(url, {**case_fields(), "sign": "1"})
    assert refused.status_code == 400 and b"Write an opinion first" in refused.content
    assert client.post(url, {**case_fields(opinion="Simple"), "sign": "1"}).status_code == 302
    assert MedicoLegalCase.objects.get().is_signed
    assert "injuries" not in client.get(url).context["form"].fields
    assert client.post(url, {"police_station": "Savar"}).status_code == 302
    assert b"Savar" in client.get(reverse("emergency:case_print", args=[visit.pk])).content


def test_a_death_from_the_screen(arrive, doctor, client, admin_a):  # noqa: F811
    visit = arrive()
    client.force_login(admin_a)
    now = timezone.localtime() - timedelta(hours=1)
    posted = {
        "died_at": f"{now:%Y-%m-%dT%H:%M}",
        "immediate_cause": "Drowning",
        "certified_by": doctor.pk,
        "brought_dead": "on",
    }
    response = client.post(reverse("emergency:death", args=[visit.pk]), posted)
    assert response.url == reverse("ipd:death_detail", args=[DeathRecord.objects.get().pk])
    assert client.get(response.url).status_code == 200


def test_every_emergency_screen_opens_and_the_register_filters(arrive, client, admin_a):
    here, gone = arrive(level=2), arrive()
    services.leave(gone, disposition="unseen")
    client.force_login(admin_a)
    for name in "board board_now add register cases cases_data".split():
        assert client.get(reverse(f"emergency:{name}")).status_code == 200, name
    for visit in (here, gone):
        assert client.get(reverse("emergency:detail", args=[visit.pk])).status_code == 200
    data = reverse("emergency:register_data")

    def numbers(**params):
        return {row["number"] for row in client.get(data, {"draw": 1, "length": 25, **params}).json()["data"]}

    assert numbers() == {here.number, gone.number}
    assert numbers(outcome="here") == {here.number}
    assert numbers(to=(timezone.localdate() - timedelta(days=1)).isoformat()) == set()


def test_who_may_read_a_medico_legal_case(arrive, signed_in_as):  # noqa: F811
    visit = arrive()
    services.save_case(visit, **case_fields())
    url = reverse("emergency:case", args=[visit.pk])
    for role, status in (("Doctor", 200), ("Nurse", 403), ("Receptionist", 403), ("Pharmacist", 403)):
        assert signed_in_as(role).get(url).status_code == status, role


def test_another_hospitals_visit_cannot_be_opened(arrive, client, admin_b):
    visit = arrive()
    client.force_login(admin_b)
    assert client.get(reverse("emergency:detail", args=[visit.pk])).status_code == 404
    assert visit.number.encode() not in client.get(reverse("emergency:board")).content
