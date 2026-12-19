"""Imaging: what may be done to a study, in what order, and who may read the result."""

import io
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

import pytest

from apps.core.tenancy import tenant_context
from apps.radiology import services
from apps.radiology.models import (
    ImagingFile,
    ImagingProcedure,
    ImagingReport,
    ImagingStudy,
    Machine,
    Modality,
    PregnancyCheck,
    StudyStatus,
)
from apps.staff.models import Doctor

pytestmark = pytest.mark.django_db


@pytest.fixture
def imaging(tenant_a, branch_a):
    services.ensure_default_imaging(tenant_a)


@pytest.fixture
def doctor(tenant_a, branch_a, user_a):
    with tenant_context(tenant_a):
        return Doctor.objects.create(
            tenant=tenant_a, user=user_a, code="D001", registration_no="A-4411", qualifications="MBBS, MD"
        )


def _patient(tenant, branch, name, gender, years):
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
def man(tenant_a, branch_a):
    return _patient(tenant_a, branch_a, "Karim Uddin", "male", 50)


@pytest.fixture
def woman(tenant_a, branch_a):
    return _patient(tenant_a, branch_a, "Rahima Khatun", "female", 30)


@pytest.fixture
def ask(tenant_a, branch_a, imaging):
    """ask(patient, "XR-CHEST-PA") -> one study."""

    def _ask(patient, code="XR-CHEST-PA", **extra):
        with tenant_context(tenant_a):
            return services.request_studies(
                tenant=tenant_a,
                patient=patient,
                branch=branch_a,
                procedures=[ImagingProcedure.objects.get(code=code)],
                **extra,
            )[0]

    return _ask


def take(study, **kwargs):
    services.start(study, pregnancy_check=kwargs.pop("pregnancy_check", ""))
    return services.complete(study, **kwargs)


def png(name="chest.png"):
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(buffer, "PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


@pytest.fixture
def signed_in_as(client, tenant_a):
    from apps.accounts.models import Role
    from apps.accounts.services import ensure_default_roles

    def sign_in(role_name):
        ensure_default_roles(tenant_a)
        user = get_user_model().objects.create_user(
            email=f"{role_name.replace(' ', '').lower()}@alpha.test",
            password="role-pass-123",
            full_name=role_name,
            tenant=tenant_a,
        )
        with tenant_context(tenant_a):
            user.roles.add(Role.objects.get(tenant=tenant_a, name=role_name))
        client.force_login(user)
        return client

    return sign_in


# ------------------------------------------------------------- the starter list


def test_the_starter_list_is_only_for_a_hospital_with_none(tenant_a, imaging):
    with tenant_context(tenant_a):
        assert {"X-ray", "Ultrasonogram", "CT scan", "MRI", "ECG"} <= set(
            Modality.objects.values_list("name", flat=True)
        )
        Modality.objects.get(code="MR").procedures.all().delete()
        assert services.ensure_default_imaging(tenant_a) is False
        assert not ImagingProcedure.objects.filter(code="MR-BRAIN").exists()


# ----------------------------------------------------------------- the request


def test_each_procedure_becomes_its_own_numbered_study(tenant_a, branch_a, man, imaging):
    with tenant_context(tenant_a):
        chest = ImagingProcedure.objects.get(code="XR-CHEST-PA")
        ecg = ImagingProcedure.objects.get(code="ECG-12")
        studies = services.request_studies(
            tenant=tenant_a, patient=man, branch=branch_a, procedures=[chest, ecg, chest]
        )
    assert len(studies) == 2
    assert len({s.number for s in studies}) == 2
    assert all(s.number.startswith("IMG") for s in studies)


def test_the_price_is_the_one_on_the_day_it_was_asked_for(tenant_a, branch_a, man, ask):
    from apps.masters.models import Service, ServiceCategory

    with tenant_context(tenant_a):
        category, _ = ServiceCategory.objects.get_or_create(tenant=tenant_a, name="Radiology", code="RADX")
        service = Service.objects.create(
            tenant=tenant_a, category=category, name="Chest film", code="CXR", base_price=Decimal("600")
        )
        ImagingProcedure.objects.filter(code="XR-CHEST-PA").update(service=service)
        study = ask(man)
        Service.objects.filter(pk=service.pk).update(base_price=Decimal("900"))
        study.refresh_from_db()
        assert study.price == Decimal("600")


# --------------------------------------------------------------------- booking


@pytest.fixture
def room(tenant_a, branch_a, imaging):
    with tenant_context(tenant_a):
        return Machine.objects.create(
            tenant=tenant_a, branch=branch_a, modality=Modality.objects.get(code="XR"), name="X-ray 1"
        )


def test_one_machine_cannot_hold_two_patients_at_once(man, woman, ask, room):
    noon = timezone.now() + timedelta(days=1)
    services.schedule(ask(man), when=noon, machine=room)
    second = ask(woman)
    with pytest.raises(ValidationError, match="taken then"):
        services.schedule(second, when=noon + timedelta(minutes=5), machine=room)
    # Ten minutes is how long a chest film has the machine, so this is the next slot.
    booked = services.schedule(second, when=noon + timedelta(minutes=10), machine=room)
    assert booked.status == StudyStatus.SCHEDULED


def test_moving_a_booking_does_not_clash_with_itself(man, ask, room):
    noon = timezone.now() + timedelta(days=1)
    study = services.schedule(ask(man), when=noon, machine=room)
    services.schedule(study, when=noon + timedelta(minutes=5), machine=room)


def test_a_machine_only_does_its_own_kind_of_study(man, ask, room):
    with pytest.raises(ValidationError, match="does not do"):
        services.schedule(ask(man, "US-WA"), when=timezone.now() + timedelta(hours=1), machine=room)


# ---------------------------------------------------------------- the pictures


def test_radiation_is_not_started_until_pregnancy_has_been_asked_about(woman, ask):
    study = ask(woman)
    with pytest.raises(ValidationError, match="Ask about pregnancy"):
        services.start(study)
    with pytest.raises(ValidationError, match="may be pregnant"):
        services.start(study, pregnancy_check=PregnancyCheck.POSSIBLE)
    started = services.start(
        study, pregnancy_check=PregnancyCheck.POSSIBLE, safety_note="Dr Alam, trauma, shielded"
    )
    assert started.status == StudyStatus.IN_PROGRESS


@pytest.mark.parametrize(("code", "who"), [("XR-CHEST-PA", "man"), ("US-WA", "woman")])
def test_the_question_is_not_asked_where_it_means_nothing(request, ask, code, who):
    study = ask(request.getfixturevalue(who), code)
    assert services.start(study).status == StudyStatus.IN_PROGRESS


def test_contrast_has_to_be_accounted_for(man, ask):
    study = services.start(ask(man, "CT-ABD-C"))
    with pytest.raises(ValidationError, match="contrast"):
        services.complete(study)
    services.complete(study, contrast_given="Iohexol 80 ml")


def test_a_study_cannot_be_cancelled_once_the_pictures_exist(man, ask):
    study = ask(man)
    with pytest.raises(ValidationError, match="Say why"):
        services.cancel(study, reason=" ")
    take(study)
    with pytest.raises(ValidationError, match="have been taken"):
        services.cancel(study, reason="changed our minds")


def test_a_file_is_what_it_contains_and_not_what_it_is_called(tenant_a, man, ask):
    study = ask(man)
    page = SimpleUploadedFile("chest.jpg", b"<html><script>alert(1)</script></html>", "image/jpeg")
    with pytest.raises(ValidationError, match="not a picture"):
        services.attach(study, [png(), page])
    with tenant_context(tenant_a):
        # All or nothing: the good one beside it is not kept either.
        assert not ImagingFile.objects.exists()
        kept = services.attach(study, [png("scan.html")])[0]
        assert kept.file.name.endswith(".png")
        dicom = SimpleUploadedFile("IM0001", b"\0" * 128 + b"DICM" + b"\0" * 40)
        assert services.attach(study, [dicom])[0].kind == "dicom"


# ------------------------------------------------------------------ the report


def test_a_report_needs_pictures_and_an_impression_before_it_is_signed(man, ask, admin_a):
    study = ask(man)
    with pytest.raises(ValidationError, match="no pictures"):
        services.save_report(study, findings="Clear")
    take(study)
    services.save_report(study, findings="Clear")
    with pytest.raises(ValidationError, match="impression"):
        services.sign_report(study, actor=admin_a)


def test_a_signed_report_is_added_to_and_never_changed(tenant_a, man, ask, admin_a, doctor):
    study = ask(man)
    take(study)
    services.save_report(study, findings="Clear", impression="Normal chest")
    services.sign_report(study, actor=admin_a)
    study.refresh_from_db()
    with pytest.raises(ValidationError, match="addendum"):
        services.save_report(study, impression="Pneumonia")
    services.add_addendum(study, text="Nodule, right apex, on second look", actor=admin_a)
    with tenant_context(tenant_a):
        report = ImagingReport.objects.get(study=study)
        assert report.impression == "Normal chest"
        assert report.signer_registration == "A-4411"
        assert report.addenda.count() == 1


def test_an_investigation_line_follows_its_study(tenant_a, branch_a, man, ask, doctor, admin_a):
    from apps.emr import services as emr

    with tenant_context(tenant_a):
        note = emr.start_consultation(tenant=tenant_a, patient=man, doctor=doctor, branch=branch_a)
        chest = ImagingProcedure.objects.get(code="XR-CHEST-PA")
        line = note.investigations.create(
            tenant=tenant_a, text=chest.name, imaging_procedure=chest, urgency="urgent"
        )
    ask(man, "ECG-12")  # somebody else's order, which must not be touched
    study = services.studies_from_investigations(note, [line])[0]
    assert (study.urgency, study.consultation_id) == ("urgent", note.pk)
    with pytest.raises(ValidationError):
        services.studies_from_investigations(note, [line])
    take(study)
    services.save_report(study, impression="Normal")
    services.sign_report(study, actor=admin_a)
    line.refresh_from_db()
    assert line.status == "done"


# --------------------------------------------------------------------- screens


def test_the_imaging_screens_open(client, admin_a, doctor, man, ask, room):
    client.force_login(admin_a)
    study = ask(man)
    for name in ("worklist", "diary", "list", "add"):
        assert client.get(reverse(f"radiology:{name}")).status_code == 200, name
    assert client.get(reverse("radiology:data"), {"draw": 1, "length": 10}).json()["data"]
    detail = reverse("radiology:detail", args=[study.pk])
    assert client.get(detail).status_code == 200
    client.post(reverse("radiology:start", args=[study.pk]))
    client.post(reverse("radiology:complete", args=[study.pk]))
    client.post(reverse("radiology:attach", args=[study.pk]), {"files": [png()]})
    edit = reverse("radiology:report_edit", args=[study.pk])
    assert "Normal chest X-ray" in client.get(edit).content.decode()
    response = client.post(edit, {"findings": "Clear", "impression": "Normal chest", "sign": "1"})
    assert response.status_code == 302
    page = client.get(detail).content.decode()
    assert "Normal chest" in page
    assert client.get(reverse("radiology:report", args=[study.pk])).status_code == 200
    assert client.get(reverse("radiology:qr", args=[study.pk]))["Content-Type"] == "image/svg+xml"


def test_a_draft_is_invisible_outside_the_reporting_room(tenant_a, man, ask, signed_in_as):
    study = ask(man)
    take(study)
    services.save_report(study, findings="ZEBRA shadow", impression="ZEBRA lesion", is_critical=True)
    doctor = signed_in_as("Doctor")
    page = doctor.get(reverse("radiology:detail", args=[study.pk]))
    assert page.status_code == 200
    assert "ZEBRA" not in page.content.decode()
    assert doctor.get(reverse("radiology:report", args=[study.pk])).status_code == 404
    assert doctor.get(reverse("radiology:report_edit", args=[study.pk])).status_code == 403
    timeline = doctor.get(reverse("patients:detail", args=[man.pk])).content.decode()
    assert "ZEBRA" not in timeline


def test_the_radiographer_takes_the_picture_and_cannot_say_what_it_shows(man, ask, signed_in_as):
    study = ask(man)
    bench = signed_in_as("Radiographer")
    assert bench.get(reverse("radiology:worklist")).status_code == 200
    bench.post(reverse("radiology:start", args=[study.pk]))
    bench.post(reverse("radiology:complete", args=[study.pk]))
    study.refresh_from_db()
    assert study.status == StudyStatus.PERFORMED
    assert bench.post(reverse("radiology:report_edit", args=[study.pk]), {}).status_code == 403


def test_a_radiologist_can_do_the_whole_job_with_their_own_role(man, ask, signed_in_as):
    study = ask(man)
    take(study)
    reader = signed_in_as("Radiologist")
    reader.post(reverse("radiology:report_edit", args=[study.pk]), {"impression": "Normal", "sign": "1"})
    study.refresh_from_db()
    assert study.is_reported


def test_a_picture_is_served_as_what_it_is_and_only_to_those_allowed(client, man, ask, admin_a, signed_in_as):
    study = ask(man)
    kept = services.attach(study, [png("<b>x</b>.html")])[0]
    url = reverse("radiology:file", args=[study.pk, kept.pk])
    client.force_login(admin_a)
    response = client.get(url)
    assert response["Content-Type"] == "image/png"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert signed_in_as("Receptionist").get(url).status_code == 403


def test_checking_a_report_gives_away_nothing_but_that_it_is_real(client, tenant_a, man, ask, admin_a):
    study = ask(man)
    url = reverse("radiology:verify", args=[tenant_a.slug, study.verify_token])
    assert study.number not in client.get(url).content.decode(), "not signed yet"
    take(study)
    services.save_report(study, impression="Cavitating lesion")
    services.sign_report(study, actor=admin_a)
    page = client.get(url).content.decode()
    assert study.number in page
    assert "Karim" not in page and "Cavitating" not in page
    elsewhere = reverse("radiology:verify", args=["beta", study.verify_token])
    assert study.number not in client.get(elsewhere).content.decode()


def test_one_hospital_never_sees_anothers_studies(client, tenant_b, admin_b, man, ask):
    study = ask(man)
    client.force_login(admin_b)
    assert client.get(reverse("radiology:detail", args=[study.pk])).status_code == 404
    with tenant_context(tenant_b):
        assert not ImagingStudy.objects.exists()


def test_the_note_offers_tests_and_scans_in_one_list(client, tenant_a, branch_a, admin_a, doctor, man, ask):
    """One box for both, so each choice says which department it belongs to."""
    from apps.emr import services as emr

    client.force_login(admin_a)
    with tenant_context(tenant_a):
        note = emr.start_consultation(tenant=tenant_a, patient=man, doctor=doctor, branch=branch_a)
        chest = ImagingProcedure.objects.get(code="XR-CHEST-PA")
    client.post(
        reverse("emr:edit", args=[note.pk]),
        {
            "chief_complaint": "Cough",
            "inv_test": [f"img:{chest.pk}"],
            "inv_text": [""],
            "inv_urgency": ["urgent"],
        },
    )
    with tenant_context(tenant_a):
        line = note.investigations.get()
        assert line.imaging_procedure_id == chest.pk and line.text == chest.name
    assert client.get(reverse("emr:detail", args=[note.pk])).status_code == 200
    client.post(reverse("emr:order_imaging", args=[note.pk]))
    with tenant_context(tenant_a):
        assert note.imaging_studies.get().urgency == "urgent"
    client.post(reverse("emr:order_imaging", args=[note.pk]))
    with tenant_context(tenant_a):
        assert note.imaging_studies.count() == 1
