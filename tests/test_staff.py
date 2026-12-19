"""Phase 8 -- doctors, their hours, their time off and the rota."""

from datetime import date, time, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

import pytest

from apps.core.tenancy import tenant_context
from apps.masters.models import Department, Designation, Service, ServiceCategory, Shift
from apps.staff.models import (
    Availability,
    CommissionBasis,
    CommissionMethod,
    CommissionRule,
    Doctor,
    Leave,
    LeaveKind,
    RosterEntry,
    Speciality,
    Weekday,
    slot_starts,
)


@pytest.fixture
def doctor_a(tenant_a, branch_a, user_a):
    with tenant_context(tenant_a):
        return Doctor.objects.create(
            tenant=tenant_a,
            user=user_a,
            code="D001",
            registration_no="A-12345",
            consultation_fee=Decimal("800"),
            followup_fee=Decimal("500"),
            emergency_fee=Decimal("1500"),
            slot_minutes=15,
            max_per_slot=1,
        )


@pytest.fixture
def evening_clinic(tenant_a, branch_a, doctor_a):
    """Tuesdays, 17:00 to 20:00. Twelve fifteen-minute slots."""
    with tenant_context(tenant_a):
        return Availability.objects.create(
            tenant=tenant_a,
            doctor=doctor_a,
            branch=branch_a,
            weekday=Weekday.TUESDAY,
            starts_at=time(17, 0),
            ends_at=time(20, 0),
        )


@pytest.mark.django_db
class TestDoctor:
    def test_a_doctor_is_a_staff_user_with_a_profile(self, tenant_a, doctor_a, user_a):
        assert doctor_a.user == user_a
        assert doctor_a.display_name.startswith("Dr.")

    def test_a_name_already_starting_with_dr_is_not_doubled(self, tenant_a, branch_a):
        from django.contrib.auth import get_user_model

        with tenant_context(tenant_a):
            user = get_user_model().objects.create_user(
                email="drkarim@alpha.test", password="x", full_name="Dr Karim Ahmed", tenant=tenant_a
            )
            doctor = Doctor.objects.create(tenant=tenant_a, user=user)
            assert doctor.display_name == "Dr Karim Ahmed", "the title was added twice"

    def test_a_doctor_code_cannot_repeat_within_a_hospital(self, tenant_a, doctor_a, user_b):
        from django.contrib.auth import get_user_model
        from django.db.utils import IntegrityError

        with tenant_context(tenant_a):
            other = get_user_model().objects.create_user(
                email="second@alpha.test", password="x", full_name="Second Doctor", tenant=tenant_a
            )
            with pytest.raises(IntegrityError):
                Doctor.objects.create(tenant=tenant_a, user=other, code="D001")

    def test_a_blank_code_may_repeat(self, tenant_a, doctor_a):
        """Not every hospital numbers its doctors; a blank is not a duplicate."""
        from django.contrib.auth import get_user_model

        with tenant_context(tenant_a):
            doctor_a.code = ""
            doctor_a.save()
            other = get_user_model().objects.create_user(
                email="third@alpha.test", password="x", full_name="Third Doctor", tenant=tenant_a
            )
            Doctor.objects.create(tenant=tenant_a, user=other, code="")

    def test_one_hospital_cannot_see_anothers_doctors(self, tenant_a, tenant_b, doctor_a):
        with tenant_context(tenant_b):
            assert Doctor.objects.count() == 0

    def test_the_fee_depends_on_the_kind_of_visit(self, tenant_a, doctor_a):
        assert doctor_a.fee_for("consultation") == Decimal("800")
        assert doctor_a.fee_for("followup") == Decimal("500")
        assert doctor_a.fee_for("emergency") == Decimal("1500")

    def test_a_doctors_fee_is_their_own_not_a_catalogue_price(self, tenant_a, doctor_a):
        """Two consultants holding the same clinic charge differently.

        Phase 6's rule is that a *service* price has one home. A consultation fee is
        not a service price: it belongs to the person. This asserts the fee really
        does live on the doctor, so nobody later "tidies" it into the price list.
        """
        stored = {f.name for f in Doctor._meta.local_fields}
        assert {"consultation_fee", "followup_fee", "emergency_fee"} <= stored

    def test_the_step_between_slots_includes_the_buffer(self, tenant_a, doctor_a):
        doctor_a.buffer_minutes = 5
        assert doctor_a.step_minutes == 20

    def test_a_doctor_who_leaves_is_hidden_not_destroyed(self, tenant_a, doctor_a):
        """Last year's prescriptions still have to name somebody."""
        with tenant_context(tenant_a):
            doctor_a.delete()
            doctor_a.refresh_from_db()
            assert doctor_a.is_deleted is True
            assert not Doctor.objects.alive().filter(pk=doctor_a.pk).exists()
            assert Doctor.objects.filter(pk=doctor_a.pk).exists()

    def test_only_bookable_doctors_are_offered(self, tenant_a, doctor_a):
        with tenant_context(tenant_a):
            assert doctor_a in Doctor.objects.bookable()
            doctor_a.takes_appointments = False
            doctor_a.save()
            assert doctor_a not in Doctor.objects.bookable()


@pytest.mark.django_db
class TestSpeciality:
    def test_specialities_come_through_the_master_registry(self):
        """Proof the Phase 6 registry is extensible from another app."""
        from apps.masters.registry import get_spec

        spec = get_spec("specialities")
        assert spec is not None
        assert spec.model_label == "staff.Speciality"

    def test_the_speciality_list_opens(self, client, admin_a, tenant_a, branch_a):
        client.force_login(admin_a)
        response = client.get(reverse("masters:list", kwargs={"slug": "specialities"}))
        assert response.status_code == 200

    def test_a_doctor_can_hold_more_than_one(self, tenant_a, doctor_a):
        with tenant_context(tenant_a):
            cardio = Speciality.objects.create(tenant=tenant_a, name="Cardiology", code="CARD")
            medicine = Speciality.objects.create(tenant=tenant_a, name="Medicine", code="MED")
            doctor_a.specialities.set([cardio, medicine])
            assert "Cardiology" in doctor_a.speciality_names
            assert "Medicine" in doctor_a.speciality_names


@pytest.mark.django_db
class TestAvailability:
    def test_a_session_that_ends_before_it_starts_is_refused(self, tenant_a, branch_a, doctor_a):
        session = Availability(
            tenant=tenant_a,
            doctor=doctor_a,
            branch=branch_a,
            weekday=Weekday.MONDAY,
            starts_at=time(20, 0),
            ends_at=time(17, 0),
        )
        with pytest.raises(ValidationError):
            session.clean()

    def test_a_session_applies_only_on_its_weekday(self, tenant_a, evening_clinic):
        tuesday = next_weekday(1)
        assert evening_clinic.applies_on(tuesday)
        assert not evening_clinic.applies_on(tuesday + timedelta(days=1))

    def test_a_session_outside_its_dates_does_not_apply(self, tenant_a, evening_clinic):
        tuesday = next_weekday(1)
        evening_clinic.valid_from = tuesday + timedelta(days=14)
        assert not evening_clinic.applies_on(tuesday)
        evening_clinic.valid_from = None
        evening_clinic.valid_to = tuesday - timedelta(days=1)
        assert not evening_clinic.applies_on(tuesday)

    def test_a_session_can_override_the_doctors_own_settings(self, tenant_a, evening_clinic):
        assert evening_clinic.effective_slot_minutes == 15
        evening_clinic.slot_minutes = 10
        assert evening_clinic.effective_slot_minutes == 10

    def test_the_same_session_cannot_be_entered_twice(self, tenant_a, branch_a, doctor_a, evening_clinic):
        from django.db.utils import IntegrityError

        with tenant_context(tenant_a), pytest.raises(IntegrityError):
            Availability.objects.create(
                tenant=tenant_a,
                doctor=doctor_a,
                branch=branch_a,
                weekday=Weekday.TUESDAY,
                starts_at=time(17, 0),
                ends_at=time(21, 0),
            )


@pytest.mark.django_db
class TestLeave:
    def test_a_whole_day_absence_covers_the_day(self, tenant_a, doctor_a):
        day = timezone.localdate() + timedelta(days=3)
        with tenant_context(tenant_a):
            Leave.objects.create(tenant=tenant_a, doctor=doctor_a, from_date=day, to_date=day)
            assert doctor_a.is_on_leave(day)
            assert not doctor_a.is_on_leave(day + timedelta(days=1))

    def test_a_part_day_absence_covers_only_its_hours(self, tenant_a, doctor_a):
        day = timezone.localdate() + timedelta(days=3)
        tz = timezone.get_current_timezone()
        with tenant_context(tenant_a):
            Leave.objects.create(
                tenant=tenant_a,
                doctor=doctor_a,
                from_date=day,
                to_date=day,
                starts_at=time(14, 0),
                ends_at=time(16, 0),
                kind=LeaveKind.SURGERY,
            )
            inside = timezone.make_aware(timezone.datetime.combine(day, time(15, 0)), tz)
            outside = timezone.make_aware(timezone.datetime.combine(day, time(18, 0)), tz)
            assert doctor_a.is_on_leave(inside)
            assert not doctor_a.is_on_leave(outside), "an afternoon in theatre closed the evening clinic"

    def test_one_time_given_without_the_other_is_refused(self, tenant_a, doctor_a):
        day = timezone.localdate()
        leave = Leave(tenant=tenant_a, doctor=doctor_a, from_date=day, to_date=day, starts_at=time(14, 0))
        with pytest.raises(ValidationError):
            leave.clean()

    def test_leave_that_ends_before_it_starts_is_refused(self, tenant_a, doctor_a):
        today = timezone.localdate()
        leave = Leave(tenant=tenant_a, doctor=doctor_a, from_date=today, to_date=today - timedelta(days=2))
        with pytest.raises(ValidationError):
            leave.clean()

    def test_the_length_counts_both_ends(self, tenant_a, doctor_a):
        today = timezone.localdate()
        leave = Leave(tenant=tenant_a, doctor=doctor_a, from_date=today, to_date=today + timedelta(days=2))
        assert leave.days == 3


@pytest.mark.django_db
class TestCommission:
    def _service(self, tenant):
        with tenant_context(tenant):
            category, _ = ServiceCategory.objects.get_or_create(
                tenant=tenant, code="SURG", defaults={"name": "Surgery"}
            )
            return Service.objects.create(
                tenant=tenant,
                name="Appendectomy",
                code="SUR-APP",
                category=category,
                base_price=Decimal("25000"),
            )

    def test_a_percentage_rule_works_out_the_share(self, tenant_a, doctor_a):
        with tenant_context(tenant_a):
            rule = CommissionRule.objects.create(
                tenant=tenant_a,
                doctor=doctor_a,
                basis=CommissionBasis.CONSULTATION,
                method=CommissionMethod.PERCENT,
                value=Decimal("60"),
            )
            assert rule.amount_on(Decimal("800")) == Decimal("480.00")

    def test_a_flat_rule_pays_the_same_whatever_the_fee(self, tenant_a, doctor_a):
        with tenant_context(tenant_a):
            rule = CommissionRule.objects.create(
                tenant=tenant_a,
                doctor=doctor_a,
                basis=CommissionBasis.REFERRAL,
                method=CommissionMethod.FLAT,
                value=Decimal("300"),
            )
            assert rule.amount_on(Decimal("5000")) == Decimal("300")

    def test_a_percentage_over_a_hundred_is_refused(self, tenant_a, doctor_a):
        rule = CommissionRule(
            tenant=tenant_a,
            doctor=doctor_a,
            basis=CommissionBasis.CONSULTATION,
            method=CommissionMethod.PERCENT,
            value=Decimal("160"),
        )
        with pytest.raises(ValidationError):
            rule.clean()

    def test_a_service_rule_has_to_name_a_service(self, tenant_a, doctor_a):
        rule = CommissionRule(
            tenant=tenant_a,
            doctor=doctor_a,
            basis=CommissionBasis.SERVICE,
            method=CommissionMethod.PERCENT,
            value=Decimal("10"),
        )
        with pytest.raises(ValidationError):
            rule.clean()

    def test_a_rule_outside_its_dates_does_not_apply(self, tenant_a, doctor_a):
        today = timezone.localdate()
        with tenant_context(tenant_a):
            rule = CommissionRule.objects.create(
                tenant=tenant_a,
                doctor=doctor_a,
                method=CommissionMethod.PERCENT,
                value=Decimal("50"),
                valid_from=today - timedelta(days=30),
                valid_to=today - timedelta(days=1),
            )
            assert not rule.applies_on(today)
            assert rule.applies_on(today - timedelta(days=5))

    def test_a_doctor_can_have_different_rules_for_different_work(self, tenant_a, doctor_a):
        """The real arrangements are not one number."""
        service = self._service(tenant_a)
        with tenant_context(tenant_a):
            CommissionRule.objects.create(
                tenant=tenant_a,
                doctor=doctor_a,
                basis=CommissionBasis.CONSULTATION,
                method=CommissionMethod.PERCENT,
                value=Decimal("60"),
            )
            CommissionRule.objects.create(
                tenant=tenant_a,
                doctor=doctor_a,
                basis=CommissionBasis.REFERRAL,
                method=CommissionMethod.PERCENT,
                value=Decimal("10"),
            )
            CommissionRule.objects.create(
                tenant=tenant_a,
                doctor=doctor_a,
                basis=CommissionBasis.SERVICE,
                service=service,
                method=CommissionMethod.FLAT,
                value=Decimal("4000"),
            )
            assert doctor_a.commission_rules.count() == 3


@pytest.mark.django_db
class TestRoster:
    def _shift(self, tenant):
        with tenant_context(tenant):
            shift, _ = Shift.objects.get_or_create(
                tenant=tenant,
                code="AM",
                defaults={"name": "Morning", "starts_at": time(7, 0), "ends_at": time(15, 0)},
            )
            return shift

    def test_the_rota_covers_nurses_as_well_as_doctors(self, tenant_a, branch_a, user_a):
        """A rota that could not include its nurses would be of very little use."""
        shift = self._shift(tenant_a)
        with tenant_context(tenant_a):
            entry = RosterEntry.objects.create(
                tenant=tenant_a,
                user=user_a,
                branch=branch_a,
                shift=shift,
                on_date=timezone.localdate(),
            )
            assert entry.user == user_a
            assert not hasattr(entry, "doctor"), "the rota should point at a person, not at a doctor"

    def test_nobody_is_put_on_the_same_shift_twice(self, tenant_a, branch_a, user_a):
        from django.db.utils import IntegrityError

        shift = self._shift(tenant_a)
        today = timezone.localdate()
        with tenant_context(tenant_a):
            RosterEntry.objects.create(
                tenant=tenant_a, user=user_a, branch=branch_a, shift=shift, on_date=today
            )
            with pytest.raises(IntegrityError):
                RosterEntry.objects.create(
                    tenant=tenant_a, user=user_a, branch=branch_a, shift=shift, on_date=today
                )

    def test_a_range_can_be_written_in_one_go(self, client, admin_a, tenant_a, branch_a, user_a):
        shift = self._shift(tenant_a)
        client.force_login(admin_a)
        start = timezone.localdate()
        response = client.post(
            reverse("staff:roster_bulk_add"),
            {
                "user": user_a.pk,
                "branch": branch_a.pk,
                "shift": shift.pk,
                "from_date": start.isoformat(),
                "to_date": (start + timedelta(days=6)).isoformat(),
            },
        )
        assert response.status_code == 302
        with tenant_context(tenant_a):
            assert RosterEntry.objects.count() == 7

    def test_a_range_can_be_limited_to_certain_weekdays(self, client, admin_a, tenant_a, branch_a, user_a):
        shift = self._shift(tenant_a)
        client.force_login(admin_a)
        start = timezone.localdate()
        client.post(
            reverse("staff:roster_bulk_add"),
            {
                "user": user_a.pk,
                "branch": branch_a.pk,
                "shift": shift.pk,
                "from_date": start.isoformat(),
                "to_date": (start + timedelta(days=13)).isoformat(),
                "weekdays": ["0", "2"],
            },
        )
        with tenant_context(tenant_a):
            days = RosterEntry.objects.values_list("on_date", flat=True)
            assert all(d.weekday() in {0, 2} for d in days)
            assert len(days) == 4

    def test_writing_the_same_range_twice_adds_nothing(self, client, admin_a, tenant_a, branch_a, user_a):
        shift = self._shift(tenant_a)
        client.force_login(admin_a)
        start = timezone.localdate()
        payload = {
            "user": user_a.pk,
            "branch": branch_a.pk,
            "shift": shift.pk,
            "from_date": start.isoformat(),
            "to_date": (start + timedelta(days=3)).isoformat(),
        }
        client.post(reverse("staff:roster_bulk_add"), payload)
        client.post(reverse("staff:roster_bulk_add"), payload)
        with tenant_context(tenant_a):
            assert RosterEntry.objects.count() == 4

    def test_a_rota_longer_than_a_quarter_is_refused(self, client, admin_a, tenant_a, branch_a, user_a):
        shift = self._shift(tenant_a)
        client.force_login(admin_a)
        start = timezone.localdate()
        client.post(
            reverse("staff:roster_bulk_add"),
            {
                "user": user_a.pk,
                "branch": branch_a.pk,
                "shift": shift.pk,
                "from_date": start.isoformat(),
                "to_date": (start + timedelta(days=400)).isoformat(),
            },
        )
        with tenant_context(tenant_a):
            assert RosterEntry.objects.count() == 0

    def test_the_feed_gives_fullcalendar_what_it_needs(self, client, admin_a, tenant_a, branch_a, user_a):
        shift = self._shift(tenant_a)
        today = timezone.localdate()
        with tenant_context(tenant_a):
            RosterEntry.objects.create(
                tenant=tenant_a, user=user_a, branch=branch_a, shift=shift, on_date=today
            )
        client.force_login(admin_a)
        response = client.get(
            reverse("staff:roster_feed"),
            {"start": today.isoformat(), "end": (today + timedelta(days=1)).isoformat()},
        )
        assert response.status_code == 200
        rows = response.json()
        assert rows and {"id", "title", "start", "end"} <= set(rows[0])


@pytest.mark.django_db
class TestSlotStarts:
    def test_a_slot_that_would_overrun_is_not_offered(self):
        """A clinic closing at 20:00 should not take a 19:55 fifteen-minute booking."""
        tz = timezone.get_current_timezone()
        start = timezone.make_aware(timezone.datetime(2026, 12, 22, 17, 0), tz)
        end = timezone.make_aware(timezone.datetime(2026, 12, 22, 20, 0), tz)
        starts = slot_starts(start, end, 15, 15)
        assert len(starts) == 12
        assert starts[-1].hour == 19 and starts[-1].minute == 45

    def test_a_buffer_widens_the_step_without_lengthening_the_slot(self):
        tz = timezone.get_current_timezone()
        start = timezone.make_aware(timezone.datetime(2026, 12, 22, 17, 0), tz)
        end = timezone.make_aware(timezone.datetime(2026, 12, 22, 18, 0), tz)
        assert len(slot_starts(start, end, 15, 15)) == 4
        assert len(slot_starts(start, end, 20, 15)) == 3


@pytest.mark.django_db
class TestStaffScreens:
    def test_every_doctor_page_opens(self, client, admin_a, tenant_a, branch_a, doctor_a):
        client.force_login(admin_a)
        for name, kwargs in [
            ("staff:doctor_list", {}),
            ("staff:doctor_add", {}),
            ("staff:directory", {}),
            ("staff:roster", {}),
            ("staff:doctor_detail", {"pk": doctor_a.pk}),
            ("staff:doctor_edit", {"pk": doctor_a.pk}),
        ]:
            response = client.get(reverse(name, kwargs=kwargs))
            assert response.status_code == 200, f"{name} returned {response.status_code}"

    def test_the_doctor_table_feed_answers(self, client, admin_a, tenant_a, doctor_a):
        client.force_login(admin_a)
        response = client.get(reverse("staff:doctor_data"), {"draw": 1})
        assert response.status_code == 200
        assert response.json()["recordsTotal"] == 1

    def test_a_signed_out_visitor_is_sent_to_the_login_page(self, client, tenant_a):
        response = client.get(reverse("staff:doctor_list"))
        assert response.status_code == 302
        assert "/login" in response["Location"]

    def test_someone_without_the_permission_is_refused(self, client, tenant_a, branch_a):
        from django.contrib.auth import get_user_model

        with tenant_context(tenant_a):
            porter = get_user_model().objects.create_user(
                email="porter2@alpha.test", password="x", full_name="Porter", tenant=tenant_a
            )
        client.force_login(porter)
        assert client.get(reverse("staff:doctor_list")).status_code == 403

    def test_one_hospital_cannot_open_anothers_doctor(
        self, client, admin_a, tenant_b, branch_b, doctor_a, user_b
    ):
        with tenant_context(tenant_b):
            theirs = Doctor.objects.create(tenant=tenant_b, user=user_b, code="X1")
        client.force_login(admin_a)
        assert client.get(reverse("staff:doctor_detail", kwargs={"pk": theirs.pk})).status_code == 404

    def test_clinic_hours_can_be_added_from_the_profile(self, client, admin_a, tenant_a, branch_a, doctor_a):
        client.force_login(admin_a)
        response = client.post(
            reverse("staff:doctor_sub_add", kwargs={"pk": doctor_a.pk, "kind": "availability"}),
            {
                "branch": branch_a.pk,
                "weekday": Weekday.WEDNESDAY,
                "starts_at": "09:00",
                "ends_at": "12:00",
                "is_active": "on",
            },
        )
        assert response.status_code == 302
        with tenant_context(tenant_a):
            assert doctor_a.availability.count() == 1

    def test_a_backwards_session_posted_to_the_form_is_refused(
        self, client, admin_a, tenant_a, branch_a, doctor_a
    ):
        client.force_login(admin_a)
        client.post(
            reverse("staff:doctor_sub_add", kwargs={"pk": doctor_a.pk, "kind": "availability"}),
            {
                "branch": branch_a.pk,
                "weekday": 2,
                "starts_at": "20:00",
                "ends_at": "09:00",
                "is_active": "on",
            },
        )
        with tenant_context(tenant_a):
            assert doctor_a.availability.count() == 0, "a session ending before it starts was saved"

    def test_an_unknown_sub_form_is_not_a_route_in(self, client, admin_a, tenant_a, doctor_a):
        client.force_login(admin_a)
        response = client.post(
            reverse("staff:doctor_sub_add", kwargs={"pk": doctor_a.pk, "kind": "payroll"}), {}
        )
        assert response.status_code == 404

    def test_a_doctor_can_be_created_for_an_existing_user(self, client, admin_a, tenant_a, branch_a):
        from django.contrib.auth import get_user_model

        with tenant_context(tenant_a):
            user = get_user_model().objects.create_user(
                email="new.doctor@alpha.test", password="x", full_name="Nasrin Huq", tenant=tenant_a
            )
            department = Department.objects.create(
                tenant=tenant_a, branch=branch_a, name="Medicine", code="MED2"
            )
            designation = Designation.objects.create(tenant=tenant_a, name="Consultant", code="CON2")
        client.force_login(admin_a)
        response = client.post(
            reverse("staff:doctor_add"),
            {
                "user": user.pk,
                "code": "D002",
                "registration_no": "A-999",
                "department": department.pk,
                "designation": designation.pk,
                "qualifications": "MBBS, FCPS",
                "experience_years": 12,
                "consultation_fee": "1000",
                "followup_fee": "600",
                "emergency_fee": "2000",
                "ward_visit_fee": "500",
                "followup_days": 15,
                "takes_appointments": "on",
                "slot_minutes": 20,
                "buffer_minutes": 0,
                "max_per_slot": 1,
                "is_active": "on",
            },
        )
        assert response.status_code == 302
        with tenant_context(tenant_a):
            assert Doctor.objects.filter(code="D002").exists()

    def test_a_user_who_is_already_a_doctor_is_not_offered_again(self, client, admin_a, tenant_a, doctor_a):
        from apps.staff.forms import DoctorForm

        form = DoctorForm(tenant=tenant_a)
        assert doctor_a.user not in form.fields["user"].queryset

    def test_a_buffer_longer_than_the_consultation_is_questioned(self, tenant_a, branch_a, doctor_a):
        from apps.staff.forms import DoctorForm

        form = DoctorForm(
            {
                "user": doctor_a.user_id,
                "slot_minutes": 10,
                "buffer_minutes": 20,
                "max_per_slot": 1,
                "followup_days": 15,
                "experience_years": 0,
                "consultation_fee": "500",
                "followup_fee": "300",
                "emergency_fee": "900",
            },
            instance=doctor_a,
            tenant=tenant_a,
        )
        assert not form.is_valid()
        assert "buffer_minutes" in form.errors


def next_weekday(weekday):
    """The next date falling on `weekday` (Monday is 0), today included."""
    today = timezone.localdate()
    return today + timedelta(days=(weekday - today.weekday()) % 7)


def test_weekday_numbers_match_pythons(self=None):
    """Monday is 0 here because it is 0 in `date.weekday()`."""
    assert Weekday.MONDAY == 0
    assert Weekday.SUNDAY == 6
    assert date(2026, 12, 21).weekday() == Weekday.MONDAY
