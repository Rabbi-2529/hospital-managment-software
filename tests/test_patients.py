"""Phase 7 -- the patient record.

The expensive mistakes a patient module can make are: two patients sharing one MRN,
one patient owning two records, a hospital seeing another hospital's patients, and a
merge that loses an allergy. Those get the most attention here.
"""

from datetime import date, timedelta

from django.urls import reverse
from django.utils import timezone

import pytest

from apps.core.tenancy import tenant_context
from apps.masters.models import Diagnosis
from apps.patients import services
from apps.patients.models import (
    AllergyKind,
    BloodGroup,
    ChronicCondition,
    NextOfKin,
    Patient,
    PatientAllergy,
    PatientDocument,
    PatientInsurance,
    PatientMerge,
    Severity,
)
from apps.patients.timeline import REGISTRY as TIMELINE_REGISTRY
from apps.patients.timeline import TimelineEvent, build, group_by_day, register_source


def make_patient(tenant, branch, name="Rahim Uddin", **extra):
    fields = {"full_name": name, "gender": "male", "date_of_birth": date(1985, 6, 1)}
    fields.update(extra)
    return services.register_patient(tenant=tenant, branch=branch, **fields)


# ------------------------------------------------------------------- the record


@pytest.mark.django_db
class TestRegistration:
    def test_a_patient_gets_an_mrn(self, tenant_a, branch_a):
        patient = make_patient(tenant_a, branch_a)
        assert patient.mrn
        assert patient.mrn.endswith("000001")

    def test_mrns_do_not_repeat(self, tenant_a, branch_a):
        numbers = {make_patient(tenant_a, branch_a, name=f"Patient {i}").mrn for i in range(10)}
        assert len(numbers) == 10, "two patients were given the same MRN"

    def test_two_hospitals_number_their_patients_independently(self, tenant_a, tenant_b, branch_a, branch_b):
        a = make_patient(tenant_a, branch_a, name="Alpha Patient")
        b = make_patient(tenant_b, branch_b, name="Beta Patient")
        assert a.mrn.endswith("000001")
        assert b.mrn.endswith("000001")
        assert a.tenant != b.tenant

    def test_an_mrn_cannot_repeat_within_a_hospital(self, tenant_a, branch_a):
        from django.db.utils import IntegrityError

        first = make_patient(tenant_a, branch_a)
        with tenant_context(tenant_a):
            clone = Patient(
                tenant=tenant_a, branch=branch_a, full_name="Impostor", gender="male", mrn=first.mrn
            )
            with pytest.raises(IntegrityError):
                clone.save()

    def test_one_hospital_cannot_see_anothers_patients(self, tenant_a, tenant_b, branch_a, branch_b):
        make_patient(tenant_a, branch_a, name="Alpha Patient")
        with tenant_context(tenant_b):
            assert Patient.objects.count() == 0

    def test_a_patient_record_knows_nothing_without_a_tenant(self, tenant_a, branch_a):
        """The fail-closed manager is the backstop behind every other guarantee here."""
        make_patient(tenant_a, branch_a)
        assert Patient.objects.count() == 0, "patients were readable with no hospital in context"


@pytest.mark.django_db
class TestAge:
    def test_age_is_worked_out_from_the_date_of_birth(self, tenant_a, branch_a):
        patient = make_patient(
            tenant_a, branch_a, date_of_birth=timezone.localdate() - timedelta(days=366 * 40)
        )
        assert 39 <= patient.age_years <= 40

    def test_an_age_given_instead_of_a_date_is_marked_estimated(self, tenant_a, branch_a):
        """Many people do not know their date of birth; the record should say so."""
        dob = Patient.dob_from_age(40)
        patient = make_patient(tenant_a, branch_a, date_of_birth=dob, dob_is_estimated=True)
        assert patient.age_years == 40
        assert patient.age_display.startswith("~"), "an estimated age was shown as though it were exact"

    def test_a_baby_is_shown_in_months_not_zero_years(self, tenant_a, branch_a):
        patient = make_patient(tenant_a, branch_a, date_of_birth=timezone.localdate() - timedelta(days=90))
        assert patient.age_years == 0
        assert "mo" in patient.age_display, "a three-month-old read as 0 years"

    def test_a_newborn_is_shown_in_days(self, tenant_a, branch_a):
        patient = make_patient(tenant_a, branch_a, date_of_birth=timezone.localdate() - timedelta(days=3))
        assert "d" in patient.age_display

    def test_age_stops_at_the_date_of_death(self, tenant_a, branch_a):
        patient = make_patient(
            tenant_a, branch_a, date_of_birth=date(1950, 1, 1), is_deceased=True, died_on=date(2000, 1, 1)
        )
        assert patient.age_years == 50, "a deceased patient kept getting older"

    def test_a_patient_with_no_date_of_birth_shows_no_age_rather_than_zero(self, tenant_a, branch_a):
        patient = make_patient(tenant_a, branch_a, date_of_birth=None)
        assert patient.age_years is None
        assert patient.age_display == "--"


@pytest.mark.django_db
class TestClinicalLists:
    def test_a_severe_allergy_is_singled_out(self, tenant_a, branch_a):
        patient = make_patient(tenant_a, branch_a)
        with tenant_context(tenant_a):
            PatientAllergy.objects.create(
                tenant=tenant_a,
                patient=patient,
                substance="Penicillin",
                kind=AllergyKind.DRUG,
                severity=Severity.LIFE_THREATENING,
            )
            PatientAllergy.objects.create(
                tenant=tenant_a, patient=patient, substance="Dust", severity=Severity.MILD
            )
            assert [a.substance for a in patient.critical_allergies] == ["Penicillin"]

    def test_the_same_allergy_cannot_be_recorded_twice(self, tenant_a, branch_a):
        from django.db.utils import IntegrityError

        patient = make_patient(tenant_a, branch_a)
        with tenant_context(tenant_a):
            PatientAllergy.objects.create(tenant=tenant_a, patient=patient, substance="Penicillin")
            with pytest.raises(IntegrityError):
                PatientAllergy.objects.create(tenant=tenant_a, patient=patient, substance="Penicillin")

    def test_the_emergency_contact_is_the_one_marked_as_such(self, tenant_a, branch_a):
        patient = make_patient(tenant_a, branch_a)
        with tenant_context(tenant_a):
            NextOfKin.objects.create(
                tenant=tenant_a,
                patient=patient,
                name="Brother",
                relationship="brother",
                is_emergency_contact=False,
            )
            NextOfKin.objects.create(
                tenant=tenant_a,
                patient=patient,
                name="Wife",
                relationship="wife",
                is_emergency_contact=True,
            )
            assert patient.emergency_contact.name == "Wife"

    def test_with_nobody_marked_the_first_contact_is_used(self, tenant_a, branch_a):
        patient = make_patient(tenant_a, branch_a)
        with tenant_context(tenant_a):
            NextOfKin.objects.create(
                tenant=tenant_a,
                patient=patient,
                name="Neighbour",
                relationship="neighbour",
                is_emergency_contact=False,
            )
            assert patient.emergency_contact.name == "Neighbour"

    def test_an_expired_policy_is_not_in_force(self, tenant_a, branch_a):
        patient = make_patient(tenant_a, branch_a)
        with tenant_context(tenant_a):
            lapsed = PatientInsurance.objects.create(
                tenant=tenant_a,
                patient=patient,
                provider="MetLife",
                policy_no="P1",
                valid_to=timezone.localdate() - timedelta(days=1),
            )
            current = PatientInsurance.objects.create(
                tenant=tenant_a,
                patient=patient,
                provider="MetLife",
                policy_no="P2",
                valid_to=timezone.localdate() + timedelta(days=30),
            )
            assert lapsed.is_in_force is False
            assert current.is_in_force is True

    def test_a_condition_can_point_at_an_icd10_code(self, tenant_a, branch_a):
        patient = make_patient(tenant_a, branch_a)
        code = Diagnosis.objects.create(code="E11.9", title="Type 2 diabetes", category="E11")
        with tenant_context(tenant_a):
            condition = ChronicCondition.objects.create(
                tenant=tenant_a, patient=patient, name="Diabetes", diagnosis=code
            )
            assert condition.diagnosis.code == "E11.9"


# ------------------------------------------------------------------ duplicates


@pytest.mark.django_db
class TestDuplicateDetection:
    def test_the_same_national_id_is_a_certain_match(self, tenant_a, branch_a):
        make_patient(tenant_a, branch_a, nid="1234567890")
        matches = services.find_duplicates(tenant=tenant_a, full_name="Someone Else", nid="1234567890")
        assert matches and matches[0].confidence == services.CERTAIN

    def test_the_same_name_and_date_of_birth_is_a_certain_match(self, tenant_a, branch_a):
        make_patient(tenant_a, branch_a, name="Rahim Uddin", date_of_birth=date(1985, 6, 1))
        matches = services.find_duplicates(
            tenant=tenant_a, full_name="rahim uddin", date_of_birth=date(1985, 6, 1)
        )
        assert matches and matches[0].confidence == services.CERTAIN

    def test_a_shared_phone_is_only_likely_not_certain(self, tenant_a, branch_a):
        """Families share a phone. Flag it, do not act on it."""
        make_patient(tenant_a, branch_a, name="Rahim Uddin", phone="01711000111")
        matches = services.find_duplicates(tenant=tenant_a, full_name="Karim Uddin", phone="01711000111")
        assert matches
        assert matches[0].confidence == services.LIKELY

    def test_a_name_on_its_own_is_only_possible(self, tenant_a, branch_a):
        make_patient(tenant_a, branch_a, name="Mohammad Ali")
        matches = services.find_duplicates(tenant=tenant_a, full_name="Mohammad Ali")
        assert matches and matches[0].confidence == services.POSSIBLE

    def test_a_short_phone_fragment_matches_nobody(self, tenant_a, branch_a):
        make_patient(tenant_a, branch_a, phone="01711000111")
        assert services.find_duplicates(tenant=tenant_a, phone="017") == []

    def test_nothing_to_go_on_returns_nothing(self, tenant_a, branch_a):
        make_patient(tenant_a, branch_a)
        assert services.find_duplicates(tenant=tenant_a) == []

    def test_a_patient_is_never_their_own_duplicate(self, tenant_a, branch_a):
        patient = make_patient(tenant_a, branch_a, nid="999")
        matches = services.find_duplicates(tenant=tenant_a, nid="999", exclude_pk=patient.pk)
        assert matches == []

    def test_duplicates_never_cross_hospitals(self, tenant_a, tenant_b, branch_a, branch_b):
        make_patient(tenant_b, branch_b, name="Rahim Uddin", nid="1234567890")
        assert services.find_duplicates(tenant=tenant_a, nid="1234567890") == []

    def test_a_merged_record_is_not_offered_as_a_duplicate(self, tenant_a, branch_a, admin_a):
        keep = make_patient(tenant_a, branch_a, name="Rahim Uddin", nid="555")
        gone = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        services.merge_patients(keep=keep, merge=gone, actor=admin_a, reason="same person")
        matches = services.find_duplicates(tenant=tenant_a, full_name="Rahim Uddin")
        assert [m.patient.pk for m in matches] == [keep.pk]

    def test_registering_through_the_form_warns_before_it_saves(self, client, admin_a, tenant_a, branch_a):
        make_patient(tenant_a, branch_a, name="Rahim Uddin", phone="01711000111")
        client.force_login(admin_a)
        response = client.post(
            reverse("patients:add"),
            {
                "full_name": "Rahim Uddin",
                "gender": "male",
                "date_of_birth": "1985-06-01",
                "phone": "01711000111",
                "branch": branch_a.pk,
                "country": "Bangladesh",
                "blood_group": BloodGroup.UNKNOWN,
                "marital_status": "unknown",
            },
        )
        assert response.status_code == 200, "a likely duplicate was saved without a word"
        assert response.context["duplicates"]
        with tenant_context(tenant_a):
            assert Patient.objects.count() == 1

    def test_the_warning_can_be_overridden(self, client, admin_a, tenant_a, branch_a):
        make_patient(tenant_a, branch_a, name="Rahim Uddin", phone="01711000111")
        client.force_login(admin_a)
        response = client.post(
            reverse("patients:add"),
            {
                "full_name": "Rahim Uddin",
                "gender": "male",
                "date_of_birth": "1985-06-01",
                "phone": "01711000111",
                "branch": branch_a.pk,
                "country": "Bangladesh",
                "blood_group": BloodGroup.UNKNOWN,
                "marital_status": "unknown",
                "ignore_duplicates": "1",
            },
        )
        assert response.status_code == 302
        with tenant_context(tenant_a):
            assert Patient.objects.count() == 2

    def test_the_live_check_answers_json(self, client, admin_a, tenant_a, branch_a):
        make_patient(tenant_a, branch_a, name="Rahim Uddin", nid="1234567890")
        client.force_login(admin_a)
        response = client.get(reverse("patients:duplicate_check"), {"nid": "1234567890"})
        assert response.status_code == 200
        matches = response.json()["matches"]
        assert matches and matches[0]["confidence"] == "certain"
        assert "name" in matches[0]


# ----------------------------------------------------------------------- merge


@pytest.mark.django_db
class TestMerge:
    def test_everything_moves_to_the_record_that_is_kept(self, tenant_a, branch_a, admin_a):
        keep = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        gone = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        with tenant_context(tenant_a):
            PatientAllergy.objects.create(tenant=tenant_a, patient=gone, substance="Penicillin")
            NextOfKin.objects.create(tenant=tenant_a, patient=gone, name="Wife", relationship="wife")
            PatientDocument.objects.create(
                tenant=tenant_a, patient=gone, title="Old X-ray", file="t/alpha/patient-docs/x.pdf"
            )

        services.merge_patients(keep=keep, merge=gone, actor=admin_a, reason="registered twice")

        with tenant_context(tenant_a):
            assert keep.allergies.count() == 1, "an allergy was lost in a merge"
            assert keep.kin.count() == 1
            assert keep.documents.count() == 1
            assert gone.allergies.count() == 0

    def test_two_records_of_one_person_usually_share_facts_and_merge_anyway(
        self, tenant_a, branch_a, admin_a
    ):
        """The duplicate of a patient carries the same allergy, by definition.

        A bulk reattach hits the per-patient uniqueness constraint and takes the
        merge down with it -- which is exactly what happened the first time a real
        pair of duplicates was merged through the screen.
        """
        keep = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        gone = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        with tenant_context(tenant_a):
            for patient in (keep, gone):
                PatientAllergy.objects.create(
                    tenant=tenant_a,
                    patient=patient,
                    substance="Penicillin",
                    severity=Severity.LIFE_THREATENING,
                )
            PatientAllergy.objects.create(tenant=tenant_a, patient=gone, substance="Sulfa")

        record = services.merge_patients(keep=keep, merge=gone, actor=admin_a, reason="same person")

        with tenant_context(tenant_a):
            assert {a.substance for a in keep.allergies.all()} == {"Penicillin", "Sulfa"}
            assert record.moved["allergies"] == 1
            assert record.left_behind["allergies"] == 1, "the clash was not recorded"

    def test_nothing_is_destroyed_when_a_row_cannot_move(self, tenant_a, branch_a, admin_a):
        keep = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        gone = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        with tenant_context(tenant_a):
            for patient in (keep, gone):
                PatientAllergy.objects.create(tenant=tenant_a, patient=patient, substance="Penicillin")
            before = PatientAllergy.objects.count()
        services.merge_patients(keep=keep, merge=gone, actor=admin_a, reason="same person")
        with tenant_context(tenant_a):
            assert PatientAllergy.objects.count() == before, "a merge deleted clinical data"

    def test_the_merged_record_is_kept_as_a_pointer(self, tenant_a, branch_a, admin_a):
        keep = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        gone = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        services.merge_patients(keep=keep, merge=gone, actor=admin_a, reason="same person")
        gone.refresh_from_db()
        assert gone.is_merged is True
        assert gone.merged_into_id == keep.pk

    def test_an_old_mrn_still_finds_the_patient(self, tenant_a, branch_a, admin_a):
        """Somebody will arrive holding the old card. They deserve an answer."""
        keep = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        gone = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        old_mrn = gone.mrn
        services.merge_patients(keep=keep, merge=gone, actor=admin_a, reason="same person")
        assert services.resolve_mrn(tenant_a, old_mrn).pk == keep.pk

    def test_a_blank_field_is_filled_but_a_filled_one_is_not_overwritten(self, tenant_a, branch_a, admin_a):
        keep = make_patient(tenant_a, branch_a, name="Rahim Uddin", phone="01711000111", nid="")
        gone = make_patient(tenant_a, branch_a, name="Rahim Uddin", phone="01999999999", nid="1234567890")
        services.merge_patients(keep=keep, merge=gone, actor=admin_a, reason="same person")
        keep.refresh_from_db()
        assert keep.phone == "01711000111", "the surviving record's own phone was overwritten"
        assert keep.nid == "1234567890", "a blank field was not filled from the other record"

    def test_a_merge_is_recorded_with_who_and_why(self, tenant_a, branch_a, admin_a):
        keep = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        gone = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        with tenant_context(tenant_a):
            PatientAllergy.objects.create(tenant=tenant_a, patient=gone, substance="Dust")
        record = services.merge_patients(keep=keep, merge=gone, actor=admin_a, reason="duplicate from 3 June")
        assert record.performed_by == admin_a
        assert record.reason == "duplicate from 3 June"
        assert record.merged_mrn == gone.mrn
        assert record.moved == {"allergies": 1}

    def test_a_patient_cannot_be_merged_into_itself(self, tenant_a, branch_a, admin_a):
        patient = make_patient(tenant_a, branch_a)
        with pytest.raises(ValueError):
            services.merge_patients(keep=patient, merge=patient, actor=admin_a)

    def test_patients_of_different_hospitals_cannot_be_merged(
        self, tenant_a, tenant_b, branch_a, branch_b, admin_a
    ):
        mine = make_patient(tenant_a, branch_a)
        theirs = make_patient(tenant_b, branch_b)
        with pytest.raises(ValueError):
            services.merge_patients(keep=mine, merge=theirs, actor=admin_a)

    def test_a_record_cannot_be_merged_twice(self, tenant_a, branch_a, admin_a):
        first = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        second = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        third = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        services.merge_patients(keep=first, merge=second, actor=admin_a)
        with pytest.raises(ValueError):
            services.merge_patients(keep=third, merge=second, actor=admin_a)

    def test_the_merge_screen_needs_a_reason(self, client, admin_a, tenant_a, branch_a, grant):
        keep = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        gone = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        client.force_login(admin_a)
        response = client.post(
            reverse("patients:merge", kwargs={"pk": keep.pk, "other_pk": gone.pk}), {"confirm": "on"}
        )
        assert response.status_code == 200
        gone.refresh_from_db()
        assert gone.is_merged is False, "a merge went through with no reason given"

    def test_the_merge_screen_merges_when_confirmed(self, client, admin_a, tenant_a, branch_a):
        keep = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        gone = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        client.force_login(admin_a)
        response = client.post(
            reverse("patients:merge", kwargs={"pk": keep.pk, "other_pk": gone.pk}),
            {"confirm": "on", "reason": "registered twice on 3 June"},
        )
        assert response.status_code == 302
        gone.refresh_from_db()
        assert gone.is_merged is True
        with tenant_context(tenant_a):
            assert PatientMerge.objects.count() == 1


# -------------------------------------------------------------------- timeline


@pytest.mark.django_db
class TestTimeline:
    def test_registration_shows_up_on_the_timeline(self, tenant_a, branch_a, admin_a):
        patient = make_patient(tenant_a, branch_a)
        events, problems = build(patient, admin_a)
        assert problems == []
        assert any(e.kind == "registration" for e in events)

    def test_events_come_back_newest_first(self, tenant_a, branch_a, admin_a):
        patient = make_patient(tenant_a, branch_a)
        with tenant_context(tenant_a):
            PatientAllergy.objects.create(
                tenant=tenant_a,
                patient=patient,
                substance="Dust",
                noted_on=timezone.localdate() + timedelta(days=1),
            )
        events, _ = build(patient, admin_a)
        assert events == sorted(events, key=lambda e: e.when, reverse=True)

    def test_a_later_phase_can_add_its_own_events(self, tenant_a, branch_a, admin_a):
        """The whole point of the registry: Phase 9 adds visits without editing this."""

        def fetch(patient, limit):
            return [TimelineEvent(when=timezone.now(), title="OPD visit", kind="visit")]

        register_source("test_visits", "Visits", fetch)
        try:
            events, _ = build(patient := make_patient(tenant_a, branch_a), admin_a)
            assert any(e.title == "OPD visit" for e in events)
            assert patient is not None
        finally:
            TIMELINE_REGISTRY.pop("test_visits", None)

    def test_a_broken_source_does_not_take_the_page_down(self, tenant_a, branch_a, admin_a):
        """A broken pharmacy module must not stop a doctor reading an allergy list."""

        def explode(patient, limit):
            raise RuntimeError("the pharmacy module is on fire")

        register_source("test_broken", "Pharmacy", explode)
        try:
            events, problems = build(make_patient(tenant_a, branch_a), admin_a)
            assert "Pharmacy" in problems
            assert any(e.kind == "registration" for e in events), "one bad source emptied the timeline"
        finally:
            TIMELINE_REGISTRY.pop("test_broken", None)

    def test_a_source_the_user_may_not_see_is_left_out(self, tenant_a, branch_a, user_a):
        register_source("test_secret", "Secret", lambda p, n: [], permission="patients.nonexistent_perm")
        try:
            patient = make_patient(tenant_a, branch_a)
            from apps.patients.timeline import available_sources

            assert "test_secret" not in {s.key for s in available_sources(user_a)}
            assert patient is not None
        finally:
            TIMELINE_REGISTRY.pop("test_secret", None)

    def test_a_date_is_accepted_as_happily_as_a_datetime(self):
        on_a_date = TimelineEvent(when=date(2026, 6, 1), title="Admitted")
        at_a_time = TimelineEvent(when=timezone.now(), title="Result")
        assert timezone.is_aware(on_a_date.when)
        assert timezone.is_aware(at_a_time.when)

    def test_a_date_only_event_is_not_given_an_invented_time(self):
        """The record page showed "00:00" against a registration nobody timed."""
        assert TimelineEvent(when=date(2026, 6, 1), title="Admitted").all_day is True
        assert TimelineEvent(when=timezone.now(), title="Result").all_day is False

    def test_something_that_is_not_a_time_is_refused(self):
        with pytest.raises(TypeError):
            TimelineEvent(when="yesterday", title="Nope")

    def test_events_group_by_day(self, tenant_a, branch_a, admin_a):
        patient = make_patient(tenant_a, branch_a)
        events, _ = build(patient, admin_a)
        days = group_by_day(events)
        assert days and "day" in days[0] and "events" in days[0]


# ------------------------------------------------------------------ the screens


@pytest.mark.django_db
class TestPatientScreens:
    def test_every_patient_page_opens(self, client, admin_a, tenant_a, branch_a):
        """A plain sweep: a view that renders is not the same as a view that posts."""
        patient = make_patient(tenant_a, branch_a)
        client.force_login(admin_a)
        for name, kwargs in [
            ("patients:list", {}),
            ("patients:add", {}),
            ("patients:duplicates", {}),
            ("patients:detail", {"pk": patient.pk}),
            ("patients:edit", {"pk": patient.pk}),
            ("patients:card", {"pk": patient.pk}),
            ("patients:qr", {"pk": patient.pk}),
        ]:
            response = client.get(reverse(name, kwargs=kwargs))
            assert response.status_code == 200, f"{name} returned {response.status_code}"

    def test_the_table_feed_answers(self, client, admin_a, tenant_a, branch_a):
        make_patient(tenant_a, branch_a)
        client.force_login(admin_a)
        response = client.get(reverse("patients:data"), {"draw": 1})
        assert response.status_code == 200
        assert response.json()["recordsTotal"] == 1

    def test_a_signed_out_visitor_is_sent_to_the_login_page(self, client, tenant_a, branch_a):
        response = client.get(reverse("patients:list"))
        assert response.status_code == 302
        assert "/login" in response["Location"]

    def test_someone_without_the_permission_is_refused(self, client, tenant_a, branch_a):
        from django.contrib.auth import get_user_model

        with tenant_context(tenant_a):
            porter = get_user_model().objects.create_user(
                email="porter@alpha.test", password="x", full_name="Porter", tenant=tenant_a
            )
        client.force_login(porter)
        assert client.get(reverse("patients:list")).status_code == 403

    def test_one_hospital_cannot_open_anothers_patient(self, client, admin_a, tenant_b, branch_a, branch_b):
        theirs = make_patient(tenant_b, branch_b)
        client.force_login(admin_a)
        assert client.get(reverse("patients:detail", kwargs={"pk": theirs.pk})).status_code == 404

    def test_registering_through_the_form_creates_a_patient(self, client, admin_a, tenant_a, branch_a):
        client.force_login(admin_a)
        response = client.post(
            reverse("patients:add"),
            {
                "full_name": "Nasrin Akter",
                "gender": "female",
                "date_of_birth": "1992-03-14",
                "phone": "01722333444",
                "branch": branch_a.pk,
                "country": "Bangladesh",
                "blood_group": "B+",
                "marital_status": "married",
            },
        )
        assert response.status_code == 302
        with tenant_context(tenant_a):
            patient = Patient.objects.get(full_name="Nasrin Akter")
            assert patient.mrn
            assert patient.registered_by == admin_a

    def test_an_age_can_be_given_instead_of_a_date_of_birth(self, client, admin_a, tenant_a, branch_a):
        client.force_login(admin_a)
        response = client.post(
            reverse("patients:add"),
            {
                "full_name": "Unknown Age",
                "gender": "male",
                "age_years": "40",
                "branch": branch_a.pk,
                "country": "Bangladesh",
                "blood_group": BloodGroup.UNKNOWN,
                "marital_status": "unknown",
            },
        )
        assert response.status_code == 302
        with tenant_context(tenant_a):
            patient = Patient.objects.get(full_name="Unknown Age")
            assert patient.dob_is_estimated is True
            assert patient.age_years == 40

    def test_neither_a_date_nor_an_age_is_refused(self, client, admin_a, tenant_a, branch_a):
        client.force_login(admin_a)
        response = client.post(
            reverse("patients:add"),
            {
                "full_name": "No Age",
                "gender": "male",
                "branch": branch_a.pk,
                "country": "Bangladesh",
                "blood_group": BloodGroup.UNKNOWN,
                "marital_status": "unknown",
            },
        )
        assert response.status_code == 200
        assert response.context["form"].errors

    def test_a_date_and_an_age_together_keep_the_date(self, client, admin_a, tenant_a, branch_a):
        """The page fills the age in from the date, so both arrive; the date is what is kept."""
        client.force_login(admin_a)
        response = client.post(
            reverse("patients:add"),
            {
                "full_name": "Both",
                "gender": "male",
                "date_of_birth": "1985-06-01",
                "age_years": "40",
                "branch": branch_a.pk,
                "country": "Bangladesh",
                "blood_group": BloodGroup.UNKNOWN,
                "marital_status": "unknown",
            },
        )
        assert response.status_code == 302
        with tenant_context(tenant_a):
            assert str(Patient.objects.get(full_name="Both").date_of_birth) == "1985-06-01"

    def test_a_date_of_birth_in_the_future_is_refused(self, client, admin_a, tenant_a, branch_a):
        client.force_login(admin_a)
        response = client.post(
            reverse("patients:add"),
            {
                "full_name": "Time Traveller",
                "gender": "male",
                "date_of_birth": (timezone.localdate() + timedelta(days=1)).isoformat(),
                "branch": branch_a.pk,
                "country": "Bangladesh",
                "blood_group": BloodGroup.UNKNOWN,
                "marital_status": "unknown",
            },
        )
        assert response.status_code == 200
        assert "date_of_birth" in response.context["form"].errors

    def test_a_patient_cannot_be_registered_at_another_hospitals_branch(
        self, client, admin_a, tenant_a, tenant_b, branch_a, branch_b
    ):
        client.force_login(admin_a)
        response = client.post(
            reverse("patients:add"),
            {
                "full_name": "Cross Border",
                "gender": "male",
                "date_of_birth": "1990-01-01",
                "branch": branch_b.pk,
                "country": "Bangladesh",
                "blood_group": BloodGroup.UNKNOWN,
                "marital_status": "unknown",
            },
        )
        assert response.status_code == 200
        assert "branch" in response.context["form"].errors

    def test_an_allergy_can_be_added_from_the_record(self, client, admin_a, tenant_a, branch_a):
        patient = make_patient(tenant_a, branch_a)
        client.force_login(admin_a)
        response = client.post(
            reverse("patients:sub_add", kwargs={"pk": patient.pk, "kind": "allergy"}),
            {
                "substance": "Penicillin",
                "kind": AllergyKind.DRUG,
                "severity": Severity.SEVERE,
                "noted_on": timezone.localdate().isoformat(),
            },
        )
        assert response.status_code == 302
        with tenant_context(tenant_a):
            allergy = patient.allergies.get()
            assert allergy.substance == "Penicillin"
            assert allergy.noted_by == admin_a

    def test_a_row_can_be_removed_from_the_record(self, client, admin_a, tenant_a, branch_a):
        patient = make_patient(tenant_a, branch_a)
        with tenant_context(tenant_a):
            kin = NextOfKin.objects.create(tenant=tenant_a, patient=patient, name="Wife", relationship="wife")
        client.force_login(admin_a)
        client.post(
            reverse("patients:sub_delete", kwargs={"pk": patient.pk, "kind": "kin", "row_pk": kin.pk})
        )
        with tenant_context(tenant_a):
            assert patient.kin.count() == 0

    def test_an_unknown_sub_form_is_not_a_route_into_the_record(self, client, admin_a, tenant_a, branch_a):
        patient = make_patient(tenant_a, branch_a)
        client.force_login(admin_a)
        response = client.post(
            reverse("patients:sub_add", kwargs={"pk": patient.pk, "kind": "prescriptions"}), {}
        )
        assert response.status_code == 404


# ---------------------------------------------------------------- patient card


@pytest.mark.django_db
class TestPatientCard:
    def test_the_qr_is_an_svg(self, client, admin_a, tenant_a, branch_a):
        patient = make_patient(tenant_a, branch_a)
        client.force_login(admin_a)
        response = client.get(reverse("patients:qr", kwargs={"pk": patient.pk}))
        assert response["Content-Type"] == "image/svg+xml"
        assert b"<svg" in response.content

    def test_the_qr_gives_away_nothing_but_the_number(self, tenant_a, branch_a):
        """Cards get photographed and left on desks."""
        patient = make_patient(tenant_a, branch_a, name="Rahim Uddin", phone="01711000111", nid="123")
        payload = patient.card_payload()
        assert patient.mrn in payload
        assert "Rahim" not in payload
        assert "01711000111" not in payload
        assert "123" not in payload

    def test_scanning_a_card_lands_on_the_record(self, client, admin_a, tenant_a, branch_a):
        patient = make_patient(tenant_a, branch_a)
        client.force_login(admin_a)
        response = client.get(reverse("patients:lookup"), {"code": patient.card_payload()})
        assert response.status_code == 302
        assert response["Location"] == reverse("patients:detail", kwargs={"pk": patient.pk})

    def test_scanning_an_old_card_follows_the_merge(self, client, admin_a, tenant_a, branch_a):
        keep = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        gone = make_patient(tenant_a, branch_a, name="Rahim Uddin")
        payload = gone.card_payload()
        services.merge_patients(keep=keep, merge=gone, actor=admin_a, reason="same person")
        client.force_login(admin_a)
        response = client.get(reverse("patients:lookup"), {"code": payload})
        assert response["Location"] == reverse("patients:detail", kwargs={"pk": keep.pk})

    def test_scanning_an_unknown_card_says_so(self, client, admin_a, tenant_a, branch_a):
        client.force_login(admin_a)
        response = client.get(reverse("patients:lookup"), {"code": "alpha:MRN-999999"}, follow=True)
        assert response.status_code == 200
        assert any("No patient" in str(m) for m in response.context["messages"])

    def test_a_card_from_another_hospital_finds_nothing(self, client, admin_a, tenant_b, branch_a, branch_b):
        theirs = make_patient(tenant_b, branch_b)
        client.force_login(admin_a)
        response = client.get(reverse("patients:lookup"), {"code": theirs.card_payload()}, follow=True)
        assert response.status_code == 200
        assert any("No patient" in str(m) for m in response.context["messages"])


# ------------------------------------------------------------ the photo capture


@pytest.mark.django_db
class TestPhotoCapture:
    def _post(self, client, branch, data_url):
        return client.post(
            reverse("patients:add"),
            {
                "full_name": "Photo Subject",
                "gender": "male",
                "date_of_birth": "1990-01-01",
                "branch": branch.pk,
                "country": "Bangladesh",
                "blood_group": BloodGroup.UNKNOWN,
                "marital_status": "unknown",
                "photo_data": data_url,
            },
        )

    def test_a_captured_photo_is_stored_as_a_file(self, client, admin_a, tenant_a, branch_a):
        # A one-pixel JPEG is enough: the point is the decoding, not the picture.
        import base64

        pixel = base64.b64encode(
            bytes.fromhex(
                "ffd8ffe000104a46494600010100000100010000ffdb004300ff"
                "c0000b080001000101011100ffc40014000100000000000000000000000000000009"
                "ffda0008010100003f00d2cf20ffd9"
            )
        ).decode()
        client.force_login(admin_a)
        response = self._post(client, branch_a, f"data:image/jpeg;base64,{pixel}")
        assert response.status_code == 302
        with tenant_context(tenant_a):
            patient = Patient.objects.get(full_name="Photo Subject")
            assert patient.photo, "the captured photo was dropped"
            assert "/alpha/" in patient.photo.name, "the photo landed outside the hospital's folder"

    def test_rubbish_in_the_photo_field_is_refused(self, client, admin_a, tenant_a, branch_a):
        client.force_login(admin_a)
        response = self._post(client, branch_a, "data:image/jpeg;base64,not-base64-at-all!!")
        assert response.status_code == 200
        assert "photo_data" in response.context["form"].errors

    def test_no_photo_is_perfectly_fine(self, client, admin_a, tenant_a, branch_a):
        client.force_login(admin_a)
        assert self._post(client, branch_a, "").status_code == 302


@pytest.mark.django_db
def test_the_date_of_birth_wins_over_the_age_the_page_fills_in(client, admin_a, tenant_a, branch_a):
    """The form fills Age (years) and months from the date of birth, so both arrive together."""
    client.force_login(admin_a)
    response = client.post(
        reverse("patients:add"),
        {
            "full_name": "Karim Ahmed",
            "gender": "male",
            "date_of_birth": "1990-03-25",
            "age_years": "36",
            "age_months": "8",
            "phone": "01719000222",
            "branch": branch_a.pk,
            "country": "Bangladesh",
            "blood_group": BloodGroup.UNKNOWN,
            "marital_status": "unknown",
        },
    )
    assert response.status_code == 302
    with tenant_context(tenant_a):
        patient = Patient.objects.get(full_name="Karim Ahmed")
    assert str(patient.date_of_birth) == "1990-03-25"
    assert not patient.dob_is_estimated
