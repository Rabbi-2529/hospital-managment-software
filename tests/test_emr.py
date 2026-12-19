"""Phase 10 -- the consultation, vitals, diagnosis, prescription and certificates."""

from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

import pytest

from apps.appointments.models import AppointmentStatus
from apps.core.tenancy import tenant_context
from apps.emr import services
from apps.emr.models import (
    Certificate,
    CertificateKind,
    Consultation,
    ConsultationDiagnosis,
    ConsultationStatus,
    FavouriteMedicine,
    Investigation,
    InvestigationStatus,
    Prescription,
    PrescriptionTemplate,
    Vitals,
)
from apps.masters.models import Diagnosis, DoseForm, Medicine
from apps.staff.models import Doctor

# --------------------------------------------------------------- fixtures


@pytest.fixture
def doctor(tenant_a, branch_a, user_a):
    with tenant_context(tenant_a):
        return Doctor.objects.create(
            tenant=tenant_a,
            user=user_a,
            code="D001",
            consultation_fee=Decimal("800"),
            followup_fee=Decimal("500"),
            slot_minutes=15,
            followup_days=15,
        )


@pytest.fixture
def patient(tenant_a, branch_a, admin_a):
    from apps.patients.services import register_patient

    with tenant_context(tenant_a):
        return register_patient(
            tenant=tenant_a,
            branch=branch_a,
            actor=admin_a,
            full_name="Rahima Khatun",
            gender="female",
            phone="+8801711000111",
            date_of_birth=timezone.localdate() - timedelta(days=365 * 34),
        )


@pytest.fixture
def medicine(tenant_a):
    with tenant_context(tenant_a):
        return Medicine.objects.create(
            tenant=tenant_a,
            brand_name="Napa",
            generic_name="Paracetamol",
            strength="500 mg",
            dose_form=DoseForm.TABLET,
            default_dose="1 tablet",
            default_frequency="1+1+1",
            default_duration="5 days",
        )


@pytest.fixture
def consultation(tenant_a, branch_a, patient, doctor, admin_a):
    with tenant_context(tenant_a):
        return services.start_consultation(
            tenant=tenant_a, patient=patient, doctor=doctor, branch=branch_a, actor=admin_a
        )


# ------------------------------------------------------- starting a note


@pytest.mark.django_db
def test_starting_a_consultation_numbers_it(tenant_a, consultation):
    with tenant_context(tenant_a):
        assert consultation.number
        assert consultation.status == ConsultationStatus.DRAFT
        assert consultation.is_editable


@pytest.mark.django_db
def test_starting_twice_lands_back_in_the_same_note(
    tenant_a, branch_a, patient, doctor, admin_a, consultation
):
    """A dropped connection must not leave two half-written notes for one visit."""
    with tenant_context(tenant_a):
        again = services.start_consultation(
            tenant=tenant_a, patient=patient, doctor=doctor, branch=branch_a, actor=admin_a
        )
        assert again.pk == consultation.pk
        assert Consultation.objects.for_patient(patient).count() == 1


@pytest.mark.django_db
def test_starting_from_an_appointment_moves_the_queue_on(tenant_a, branch_a, patient, doctor, admin_a):
    from datetime import time

    from apps.appointments import services as appointment_services
    from apps.staff.models import Availability

    with tenant_context(tenant_a):
        for weekday in range(7):
            Availability.objects.create(
                tenant=tenant_a,
                doctor=doctor,
                branch=branch_a,
                weekday=weekday,
                starts_at=time(10, 0),
                ends_at=time(13, 0),
            )
        appointment = appointment_services.book(
            tenant=tenant_a,
            patient=patient,
            doctor=doctor,
            branch=branch_a,
            actor=admin_a,
            start_at=timezone.localtime().replace(hour=10, minute=0, second=0, microsecond=0)
            + timedelta(days=1),
        )
        note = services.start_consultation(
            tenant=tenant_a,
            patient=patient,
            doctor=doctor,
            branch=branch_a,
            actor=admin_a,
            appointment=appointment,
        )
        appointment.refresh_from_db()
        assert note.appointment_id == appointment.pk
        assert appointment.status == AppointmentStatus.IN_CONSULTATION


# -------------------------------------------------------------- vitals


@pytest.mark.django_db
def test_bmi_is_computed_and_never_stored(tenant_a, consultation, admin_a):
    with tenant_context(tenant_a):
        vitals = services.record_vitals(
            consultation=consultation,
            actor=admin_a,
            weight_kg=Decimal("62"),
            height_cm=Decimal("160"),
        )
        assert float(vitals.bmi) == pytest.approx(24.2, abs=0.1)
        assert not hasattr(vitals, "bmi_value")
        assert "bmi" not in {f.name for f in Vitals._meta.get_fields()}


@pytest.mark.django_db
def test_bmi_bands_follow_the_asian_cut_offs(tenant_a, consultation, admin_a):
    """23 is overweight here, not 25: the WHO Asian cut-offs, for the population
    this system serves."""
    with tenant_context(tenant_a):
        vitals = services.record_vitals(
            consultation=consultation,
            actor=admin_a,
            weight_kg=Decimal("60"),
            height_cm=Decimal("160"),
        )
        assert float(vitals.bmi) == pytest.approx(23.4, abs=0.1)
        assert "verweight" in vitals.bmi_band


@pytest.mark.django_db
def test_a_high_reading_is_flagged_as_concerning(tenant_a, consultation, admin_a):
    with tenant_context(tenant_a):
        vitals = services.record_vitals(
            consultation=consultation, actor=admin_a, systolic=186, diastolic=112, pulse=96
        )
        assert vitals.is_concerning
        assert vitals.blood_pressure == "186/112"


@pytest.mark.django_db
def test_vitals_can_be_taken_without_a_consultation(tenant_a, patient, admin_a):
    """A nurse at the desk takes a blood pressure before any doctor is involved."""
    with tenant_context(tenant_a):
        vitals = services.record_vitals(
            patient=patient, tenant=tenant_a, actor=admin_a, systolic=120, diastolic=80
        )
        assert vitals.consultation_id is None
        assert vitals.patient_id == patient.pk


# ------------------------------------------------------------ diagnosis


@pytest.mark.django_db
def test_setting_diagnoses_replaces_rather_than_merges(tenant_a, consultation, admin_a):
    with tenant_context(tenant_a):
        services.set_diagnoses(consultation, [{"text": "Dengue fever"}], actor=admin_a)
        services.set_diagnoses(consultation, [{"text": "Enteric fever"}], actor=admin_a)
        rows = list(ConsultationDiagnosis.objects.filter(consultation=consultation))
        assert len(rows) == 1
        assert rows[0].text == "Enteric fever"


@pytest.mark.django_db
def test_exactly_one_diagnosis_is_primary(tenant_a, consultation, admin_a):
    with tenant_context(tenant_a):
        services.set_diagnoses(
            consultation,
            [{"text": "Anaemia"}, {"text": "Hypertension"}, {"text": "Diabetes"}],
            actor=admin_a,
        )
        rows = ConsultationDiagnosis.objects.filter(consultation=consultation)
        assert rows.filter(is_primary=True).count() == 1
        # Nobody said which, so the first one written becomes the main one.
        assert rows.order_by("pk").first().is_primary


@pytest.mark.django_db
def test_a_coded_diagnosis_keeps_its_icd_code(tenant_a, consultation, admin_a):
    with tenant_context(tenant_a):
        coded = Diagnosis.objects.create(code="A90", title="Dengue fever")
        services.set_diagnoses(consultation, [{"coded": coded}], actor=admin_a)
        row = ConsultationDiagnosis.objects.get(consultation=consultation)
        assert row.coded_id == coded.pk
        assert "A90" in row.label


# --------------------------------------------------------- prescription


@pytest.mark.django_db
def test_a_prescription_line_keeps_the_name_it_was_written_with(tenant_a, consultation, medicine, admin_a):
    """The catalogue can rename or retire the medicine; the prescription must
    still say what the patient was handed."""
    with tenant_context(tenant_a):
        prescription = services.save_prescription(
            consultation,
            [{"medicine": medicine, "dose": "1 tab", "frequency": "1+0+1", "duration": "7 days"}],
            actor=admin_a,
        )
        line = prescription.items.get()
        assert line.written_as == medicine.label
        assert line.generic_name == "Paracetamol"

        medicine.brand_name = "Renamed"
        medicine.save()
        line.refresh_from_db()
        assert line.written_as != "Renamed"


@pytest.mark.django_db
def test_a_medicine_not_in_the_catalogue_can_still_be_written(tenant_a, consultation, admin_a):
    with tenant_context(tenant_a):
        prescription = services.save_prescription(
            consultation,
            [{"written_as": "Imported antiviral", "dose": "1", "frequency": "1+0+0"}],
            actor=admin_a,
        )
        line = prescription.items.get()
        assert line.medicine_id is None
        assert line.written_as == "Imported antiviral"


@pytest.mark.django_db
def test_directions_read_as_a_sentence(tenant_a, consultation, medicine, admin_a):
    with tenant_context(tenant_a):
        prescription = services.save_prescription(
            consultation,
            [
                {
                    "medicine": medicine,
                    "dose": "1 tablet",
                    "frequency": "1+0+1",
                    "duration": "5 days",
                    "instructions": "after food",
                }
            ],
            actor=admin_a,
        )
        directions = prescription.items.get().directions
        assert "1 tablet" in directions
        assert "1+0+1" in directions
        assert "5 days" in directions
        assert "after food" in directions


@pytest.mark.django_db
def test_prescribing_remembers_what_this_doctor_uses(tenant_a, branch_a, patient, doctor, medicine, admin_a):
    with tenant_context(tenant_a):
        for _ in range(2):
            note = Consultation.objects.create(
                tenant=tenant_a,
                patient=patient,
                doctor=doctor,
                branch=branch_a,
                number=f"C{_}",
                seen_at=timezone.now(),
            )
            services.save_prescription(note, [{"medicine": medicine, "dose": "1 tab"}], actor=admin_a)
        favourite = FavouriteMedicine.objects.get(doctor=doctor, medicine=medicine)
        assert favourite.times_used == 2


@pytest.mark.django_db
def test_saving_a_prescription_again_replaces_its_lines(tenant_a, consultation, medicine, admin_a):
    with tenant_context(tenant_a):
        services.save_prescription(consultation, [{"medicine": medicine}], actor=admin_a)
        services.save_prescription(consultation, [{"written_as": "Something else"}], actor=admin_a)
        assert Prescription.objects.filter(consultation=consultation).count() == 1
        prescription = Prescription.objects.get(consultation=consultation)
        assert prescription.items.count() == 1
        assert prescription.items.get().written_as == "Something else"


@pytest.mark.django_db
def test_a_template_can_be_poured_into_a_new_note(tenant_a, doctor, medicine):
    with tenant_context(tenant_a):
        template = PrescriptionTemplate.objects.create(
            tenant=tenant_a,
            doctor=doctor,
            name="Fever pack",
            lines=[{"medicine": medicine.pk, "written_as": medicine.label, "dose": "1 tab"}],
        )
        lines = services.apply_template(template)
        template.refresh_from_db()
        assert len(lines) == 1
        assert template.times_used == 1


# -------------------------------------------------------- investigations


@pytest.mark.django_db
def test_investigations_already_sent_to_the_lab_are_left_alone(tenant_a, branch_a, consultation, admin_a):
    """Once a sample exists in the world, deleting the request is a lie."""
    from apps.lab import services as lab_services
    from apps.lab.models import LabTest

    with tenant_context(tenant_a):
        test = LabTest.objects.create(tenant=tenant_a, name="CBC", code="CBC")
        services.set_investigations(consultation, [{"lab_test": test}], actor=admin_a)
        investigation = Investigation.objects.get(consultation=consultation)
        order = lab_services.place_order(
            tenant=tenant_a,
            patient=consultation.patient,
            branch=branch_a,
            tests=[test],
            actor=admin_a,
        )
        investigation.lab_order = order
        investigation.status = InvestigationStatus.ORDERED
        investigation.save()

        services.set_investigations(consultation, [], actor=admin_a)
        assert Investigation.objects.filter(consultation=consultation).count() == 1


# -------------------------------------------------------------- signing


@pytest.mark.django_db
def test_an_empty_note_cannot_be_signed(tenant_a, consultation, admin_a):
    with tenant_context(tenant_a):
        with pytest.raises(services.ConsultationError):
            services.sign(consultation, actor=admin_a)


@pytest.mark.django_db
def test_signing_closes_the_note_to_editing(tenant_a, consultation, admin_a):
    with tenant_context(tenant_a):
        consultation.chief_complaint = "Fever for three days"
        consultation.save()
        services.sign(consultation, actor=admin_a)
        consultation.refresh_from_db()
        assert consultation.is_signed
        assert not consultation.is_editable
        assert consultation.signed_at is not None
        with pytest.raises(services.ConsultationError):
            services.save_prescription(consultation, [{"written_as": "Late addition"}])


@pytest.mark.django_db
def test_amending_reopens_the_note_and_keeps_the_reason(tenant_a, consultation, admin_a):
    with tenant_context(tenant_a):
        consultation.chief_complaint = "Fever"
        consultation.save()
        services.sign(consultation, actor=admin_a)
        services.amend(consultation, reason="Wrong dose typed", actor=admin_a)
        consultation.refresh_from_db()
        # Reopened, so a draft again -- but the reason is on the record, and
        # signing it a second time marks it amended rather than plainly signed.
        assert consultation.status == ConsultationStatus.DRAFT
        assert consultation.is_editable
        assert "Wrong dose typed" in consultation.amendment_reason

        services.sign(consultation, actor=admin_a)
        consultation.refresh_from_db()
        assert consultation.status == ConsultationStatus.AMENDED


@pytest.mark.django_db
def test_amending_needs_a_reason(tenant_a, consultation, admin_a):
    with tenant_context(tenant_a):
        consultation.chief_complaint = "Fever"
        consultation.save()
        services.sign(consultation, actor=admin_a)
        with pytest.raises(services.ConsultationError):
            services.amend(consultation, reason="   ", actor=admin_a)


@pytest.mark.django_db
def test_a_draft_cannot_be_amended(tenant_a, consultation, admin_a):
    with tenant_context(tenant_a):
        with pytest.raises(services.ConsultationError):
            services.amend(consultation, reason="nothing to amend", actor=admin_a)


@pytest.mark.django_db
def test_signing_books_the_follow_up_it_promised(tenant_a, branch_a, patient, doctor, admin_a, consultation):
    from datetime import time

    from apps.appointments.models import Appointment
    from apps.staff.models import Availability

    with tenant_context(tenant_a):
        for weekday in range(7):
            Availability.objects.create(
                tenant=tenant_a,
                doctor=doctor,
                branch=branch_a,
                weekday=weekday,
                starts_at=time(10, 0),
                ends_at=time(13, 0),
            )
        consultation.chief_complaint = "Fever"
        consultation.follow_up_on = timezone.localdate() + timedelta(days=7)
        consultation.save()
        services.sign(consultation, actor=admin_a)
        booked = Appointment.objects.filter(patient=patient, doctor=doctor)
        assert booked.exists()


@pytest.mark.django_db
def test_a_full_clinic_does_not_stop_the_doctor_signing(tenant_a, consultation, admin_a):
    """No availability at all, so no follow-up slot exists. Signing must still work:
    the note is the clinical record, the appointment is a convenience."""
    with tenant_context(tenant_a):
        consultation.chief_complaint = "Fever"
        consultation.follow_up_on = timezone.localdate() + timedelta(days=7)
        consultation.save()
        services.sign(consultation, actor=admin_a)
        consultation.refresh_from_db()
        assert consultation.is_signed


# --------------------------------------------------------- certificates


@pytest.mark.django_db
def test_a_certificate_copies_the_doctors_credentials(tenant_a, consultation, doctor, admin_a):
    """Printed next year, it must still say what it said when it was signed."""
    with tenant_context(tenant_a):
        doctor.qualifications = "MBBS, FCPS (Medicine)"
        doctor.registration_no = "BMDC-A-12345"
        doctor.save()
        certificate = services.issue_certificate(
            consultation=consultation,
            actor=admin_a,
            kind=CertificateKind.SICK_LEAVE,
            from_date=timezone.localdate(),
            to_date=timezone.localdate() + timedelta(days=2),
        )
        assert certificate.doctor_qualifications == "MBBS, FCPS (Medicine)"
        assert certificate.doctor_registration == "BMDC-A-12345"
        assert certificate.number

        doctor.qualifications = "MBBS"
        doctor.save()
        certificate.refresh_from_db()
        assert certificate.doctor_qualifications == "MBBS, FCPS (Medicine)"


@pytest.mark.django_db
def test_a_sick_leave_certificate_counts_its_days(tenant_a, consultation, admin_a):
    with tenant_context(tenant_a):
        certificate = services.issue_certificate(
            consultation=consultation,
            actor=admin_a,
            kind=CertificateKind.SICK_LEAVE,
            from_date=timezone.localdate(),
            to_date=timezone.localdate() + timedelta(days=4),
        )
        assert certificate.days == 5


# ------------------------------------------------------------- tenancy


@pytest.mark.django_db
def test_one_hospitals_consultations_are_invisible_to_another(tenant_a, tenant_b, consultation):
    with tenant_context(tenant_b):
        assert Consultation.objects.count() == 0
    with tenant_context(tenant_a):
        assert Consultation.objects.count() == 1


@pytest.mark.django_db
def test_a_consultation_number_can_repeat_across_hospitals(
    tenant_a, tenant_b, branch_a, branch_b, patient, doctor, user_b
):
    with tenant_context(tenant_a):
        first = Consultation.objects.create(
            tenant=tenant_a,
            patient=patient,
            doctor=doctor,
            branch=branch_a,
            number="C-0001",
            seen_at=timezone.now(),
        )
    with tenant_context(tenant_b):
        from apps.patients.models import Patient

        other = Patient.objects.create(
            tenant=tenant_b,
            branch=branch_b,
            mrn="MRN-B-1",
            full_name="Someone Else",
            gender="male",
        )
        other_doctor = Doctor.objects.create(
            tenant=tenant_b, user=user_b, code="D001", consultation_fee=Decimal("500")
        )
        second = Consultation.objects.create(
            tenant=tenant_b,
            patient=other,
            doctor=other_doctor,
            branch=branch_b,
            number="C-0001",
            seen_at=timezone.now(),
        )
    assert first.number == second.number


# --------------------------------------------------------------- screens


@pytest.mark.django_db
def test_the_consultation_screens_render(client, tenant_a, admin_a, consultation, medicine):
    client.force_login(admin_a)
    for name, args in [
        ("emr:list", ()),
        ("emr:clinic", ()),
        ("emr:detail", (consultation.pk,)),
        ("emr:edit", (consultation.pk,)),
        ("emr:print", (consultation.pk,)),
    ]:
        response = client.get(reverse(name, args=args))
        assert response.status_code == 200, f"{name} returned {response.status_code}"


@pytest.mark.django_db
def test_the_console_saves_a_whole_note_in_one_post(client, tenant_a, admin_a, consultation, medicine):
    """One screen, one POST: the diagnosis rows, the prescription and the
    investigations all arrive together as parallel lists."""
    client.force_login(admin_a)
    coded = None
    with tenant_context(tenant_a):
        coded = Diagnosis.objects.create(code="A90", title="Dengue fever")
    response = client.post(
        reverse("emr:edit", args=(consultation.pk,)),
        {
            "action": "save",
            "chief_complaint": "Fever for three days",
            "history_present": "No rash, no bleeding.",
            "examination": "Alert, febrile.",
            "advice": "Plenty of fluids.",
            "diagnosis_coded": [str(coded.pk)],
            "diagnosis_text": [""],
            "diagnosis_certainty": ["confirmed"],
            "diagnosis_primary": "0",
            "rx_medicine": [str(medicine.pk)],
            "rx_written_as": [""],
            "rx_dose": ["1 tablet"],
            "rx_frequency": ["1+0+1"],
            "rx_duration": ["5 days"],
            "rx_route": ["oral"],
            "rx_instructions": ["after food"],
            "inv_test": [""],
            "inv_text": ["Dengue NS1"],
            "inv_urgency": ["urgent"],
        },
    )
    assert response.status_code in (200, 302)
    with tenant_context(tenant_a):
        consultation.refresh_from_db()
        assert consultation.chief_complaint == "Fever for three days"
        assert ConsultationDiagnosis.objects.filter(consultation=consultation).count() == 1
        assert Prescription.objects.get(consultation=consultation).items.count() == 1
        assert Investigation.objects.filter(consultation=consultation).count() == 1


@pytest.mark.django_db
def test_the_medicine_picker_searches_brand_and_generic(client, tenant_a, admin_a, medicine):
    client.force_login(admin_a)
    for term in ("Napa", "Paracet"):
        response = client.get(f"/select2/medicine/?q={term}")
        assert response.status_code == 200
        assert response.json()["results"], f"searching {term!r} found nothing"


def note_post(**overrides):
    """What the console posts with no rows at all."""
    return {"action": "save", "chief_complaint": "Cough", **overrides}


RX_ROW = ("medicine", "written_as", "dose", "frequency", "duration", "route", "instructions")


def rx_rows(*rows):
    return {f"rx_{name}": [row.get(name, "") for row in rows] for name in RX_ROW}


@pytest.mark.django_db
def test_a_handwritten_line_does_not_shift_the_next_medicines_dose(
    client, tenant_a, admin_a, consultation, medicine
):
    client.force_login(admin_a)
    rows = rx_rows(
        {"written_as": "Imported syrup", "dose": "10 ml", "route": "oral"},
        {"medicine": str(medicine.pk), "dose": "1 tablet", "route": "oral"},
    )
    client.post(reverse("emr:edit", args=(consultation.pk,)), note_post(**rows))
    with tenant_context(tenant_a):
        lines = {
            i.written_as: i.dose for i in Prescription.objects.get(consultation=consultation).items.all()
        }
    assert lines == {"Imported syrup": "10 ml", medicine.label: "1 tablet"}


@pytest.mark.django_db
def test_rows_of_unequal_length_are_refused_and_nothing_is_saved(
    client, tenant_a, admin_a, consultation, medicine
):
    """An empty select posts nothing. If the page ever lets that happen, guessing
    which dose belongs to which medicine is the one thing the server must not do."""
    client.force_login(admin_a)
    rows = rx_rows(
        {"written_as": "Imported syrup", "dose": "10 ml"},
        {"medicine": str(medicine.pk), "dose": "1 tablet"},
    )
    rows["rx_medicine"] = [str(medicine.pk)]
    response = client.post(reverse("emr:edit", args=(consultation.pk,)), note_post(**rows))
    assert response.status_code == 200
    assert "Cough" in response.content.decode(), "what the doctor typed must still be on the page"
    with tenant_context(tenant_a):
        assert not Prescription.objects.filter(consultation=consultation).exists()
        consultation.refresh_from_db()
        assert consultation.chief_complaint == ""


@pytest.mark.django_db
def test_every_row_select_on_the_console_has_a_blank_option(client, admin_a, consultation):
    """The page's half of the same promise."""
    import re

    client.force_login(admin_a)
    page = client.get(reverse("emr:edit", args=(consultation.pk,))).content.decode()
    selects = re.findall(r'<select name="(?:rx_medicine|diagnosis_coded|inv_test)"[^>]*>(.{0,30})', page)
    assert len(selects) >= 3
    assert all(after.startswith('<option value="">') for after in selects)


@pytest.mark.django_db
def test_switching_a_line_to_another_medicine_changes_the_printed_name(
    client, tenant_a, admin_a, consultation, medicine
):
    client.force_login(admin_a)
    with tenant_context(tenant_a):
        other = Medicine.objects.create(tenant=tenant_a, brand_name="Seclo", generic_name="Omeprazole")
    url = reverse("emr:edit", args=(consultation.pk,))
    client.post(url, note_post(**rx_rows({"medicine": str(medicine.pk)})))
    client.post(url, note_post(**rx_rows({"medicine": str(other.pk), "written_as": medicine.label})))
    with tenant_context(tenant_a):
        line = Prescription.objects.get(consultation=consultation).items.get()
        assert line.written_as == other.label


@pytest.mark.django_db
def test_an_unusual_frequency_survives_reopening_the_note(client, tenant_a, admin_a, consultation, medicine):
    client.force_login(admin_a)
    with tenant_context(tenant_a):
        services.save_prescription(consultation, [{"medicine": medicine, "frequency": "every 36 hours"}])
    page = client.get(reverse("emr:edit", args=(consultation.pk,))).content.decode()
    assert '<option value="every 36 hours" selected>' in page


@pytest.mark.django_db
def test_the_vitals_chart_data_is_json_not_python(client, tenant_a, admin_a, consultation):
    """A datetime printed into the script would stop every button on the page."""
    import json
    import re

    client.force_login(admin_a)
    with tenant_context(tenant_a):
        services.record_vitals(consultation=consultation, systolic=120, diastolic=80)
    page = client.get(reverse("emr:edit", args=(consultation.pk,))).content.decode()
    data = re.search(r'<script id="vitals-data"[^>]*>(.*?)</script>', page, re.S).group(1)
    assert json.loads(data)[0]["systolic"] == 120
    assert "datetime.datetime" not in page


@pytest.mark.django_db
def test_saving_a_draft_twice_counts_the_medicine_once(tenant_a, consultation, medicine):
    with tenant_context(tenant_a):
        for _ in range(3):
            services.save_prescription(consultation, [{"medicine": medicine}])
        assert FavouriteMedicine.objects.get(medicine=medicine).times_used == 1


@pytest.mark.django_db
def test_the_documents_a_patient_leaves_with_render(client, tenant_a, admin_a, consultation, medicine):
    client.force_login(admin_a)
    with tenant_context(tenant_a):
        prescription = services.save_prescription(consultation, [{"medicine": medicine, "dose": "1 tablet"}])
    client.post(
        reverse("emr:certificate_add", args=(consultation.pk,)),
        {
            "kind": CertificateKind.SICK_LEAVE,
            "issued_on": "2026-12-17",
            "from_date": "2026-12-17",
            "to_date": "2026-12-19",
            "body": "",
        },
    )
    with tenant_context(tenant_a):
        certificate = Certificate.objects.get(consultation=consultation)
    assert certificate.body, "a blank body gets the usual wording"
    for name, pk, expected in [
        ("emr:prescription_print", prescription.pk, medicine.brand_name),
        ("emr:certificate_print", certificate.pk, certificate.number),
    ]:
        response = client.get(reverse(name, args=(pk,)))
        assert response.status_code == 200
        assert expected in response.content.decode()
