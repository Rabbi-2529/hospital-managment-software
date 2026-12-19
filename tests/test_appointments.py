"""Phase 9 -- booking, the slot engine, the OPD queue and reminders."""

from datetime import time, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

import pytest

from apps.appointments import services
from apps.appointments.models import (
    OCCUPYING_STATUSES,
    Appointment,
    AppointmentSource,
    AppointmentStatus,
    Reminder,
    VisitKind,
    WaitingListEntry,
    default_reminder_times,
)
from apps.appointments.slots import day_summary, find_slot, next_free_slots, slots_for
from apps.core.tenancy import tenant_context
from apps.patients.models import Patient
from apps.staff.models import Availability, Doctor, Leave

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
            emergency_fee=Decimal("1500"),
            slot_minutes=15,
            max_per_slot=1,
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
            email="rahima@example.test",
            date_of_birth=timezone.localdate() - timedelta(days=365 * 34),
        )


@pytest.fixture
def clinic(tenant_a, branch_a, doctor):
    """A clinic every day of the week, 10:00 to 13:00. Twelve slots a day."""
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
    return doctor


@pytest.fixture
def tomorrow():
    return timezone.localdate() + timedelta(days=1)


def bring_due(appointment):
    """Pull every queued reminder into the past, keeping their moments distinct.

    One `.update()` would set them all to the same instant and collide with the
    "one reminder per channel per moment" constraint -- which is the constraint
    doing its job, not a problem to work around.
    """
    now = timezone.now()
    for n, reminder in enumerate(appointment.reminders.order_by("pk")):
        reminder.send_at = now - timedelta(minutes=n + 1)
        reminder.save(update_fields=["send_at"])


def at(day, hour, minute=0):
    return timezone.make_aware(
        timezone.datetime.combine(day, time(hour, minute)), timezone.get_current_timezone()
    )


# ------------------------------------------------------------ slot engine


@pytest.mark.django_db
class TestSlots:
    def test_a_clinic_turns_into_slots(self, tenant_a, branch_a, clinic, tomorrow):
        with tenant_context(tenant_a):
            slots = slots_for(clinic, tomorrow, branch_a)
            assert len(slots) == 12
            assert slots[0].start.hour == 10
            assert slots[-1].start.hour == 12 and slots[-1].start.minute == 45

    def test_a_day_with_no_clinic_has_no_slots(self, tenant_a, branch_a, doctor, tomorrow):
        with tenant_context(tenant_a):
            assert slots_for(doctor, tomorrow, branch_a) == []

    def test_a_day_off_has_no_slots(self, tenant_a, branch_a, clinic, tomorrow):
        with tenant_context(tenant_a):
            Leave.objects.create(tenant=tenant_a, doctor=clinic, from_date=tomorrow, to_date=tomorrow)
            assert slots_for(clinic, tomorrow, branch_a) == []

    def test_an_hour_in_theatre_closes_only_that_hour(self, tenant_a, branch_a, clinic, tomorrow):
        """Part-day leave is the common case, and it must not void the whole day."""
        with tenant_context(tenant_a):
            Leave.objects.create(
                tenant=tenant_a,
                doctor=clinic,
                from_date=tomorrow,
                to_date=tomorrow,
                starts_at=time(11, 0),
                ends_at=time(12, 0),
            )
            starts = [s.start.strftime("%H:%M") for s in slots_for(clinic, tomorrow, branch_a)]
            assert "10:45" in starts
            assert "11:00" not in starts
            assert "11:45" not in starts
            assert "12:00" in starts

    def test_a_booked_slot_shows_as_taken(self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a):
        with tenant_context(tenant_a):
            services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            slots = {s.start.strftime("%H:%M"): s for s in slots_for(clinic, tomorrow, branch_a)}
            assert slots["10:00"].taken == 1
            assert slots["10:00"].free == 0
            assert not slots["10:00"].is_open
            assert slots["10:15"].is_open

    def test_a_full_slot_is_still_listed_so_the_desk_can_see_why(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        """A gap in the list looks like a bug; "10:00 is full" is information."""
        with tenant_context(tenant_a):
            services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            starts = [s.start.strftime("%H:%M") for s in slots_for(clinic, tomorrow, branch_a)]
            assert "10:00" in starts

    def test_a_past_slot_is_not_open(self, tenant_a, branch_a, clinic):
        with tenant_context(tenant_a):
            yesterday = timezone.localdate() - timedelta(days=1)
            slots = slots_for(clinic, yesterday, branch_a, include_past=True)
            assert slots and all(s.is_past for s in slots)
            assert not any(s.is_open for s in slots)

    def test_a_cancelled_appointment_gives_the_slot_back(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            services.cancel(appointment, actor=admin_a, reason="Patient rang to call it off")
            slots = {s.start.strftime("%H:%M"): s for s in slots_for(clinic, tomorrow, branch_a)}
            assert slots["10:00"].is_open

    def test_a_no_show_does_not_give_the_slot_back(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        """The doctor sat through it. Reselling the hour afterwards would be a fiction."""
        assert AppointmentStatus.NO_SHOW in OCCUPYING_STATUSES

    def test_the_next_free_slots_skip_days_off(self, tenant_a, branch_a, clinic, admin_a):
        with tenant_context(tenant_a):
            start = timezone.localdate()
            Leave.objects.create(
                tenant=tenant_a, doctor=clinic, from_date=start, to_date=start + timedelta(days=2)
            )
            slots = next_free_slots(clinic, branch_a, days=10, limit=3)
            assert slots
            assert all(s.start.date() > start + timedelta(days=2) for s in slots)

    def test_the_day_summary_counts_what_is_left(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        with tenant_context(tenant_a):
            services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            summary = day_summary(clinic, tomorrow, branch_a)
            assert summary["slots"] == 12
            assert summary["booked"] == 1
            assert summary["free"] == 11

    def test_a_time_that_is_not_a_slot_boundary_is_not_found(self, tenant_a, branch_a, clinic, tomorrow):
        with tenant_context(tenant_a):
            assert find_slot(clinic, at(tomorrow, 10, 0), branch_a) is not None
            assert find_slot(clinic, at(tomorrow, 10, 7), branch_a) is None
            assert find_slot(clinic, at(tomorrow, 15, 0), branch_a) is None


# --------------------------------------------------------------- booking


@pytest.mark.django_db
class TestBooking:
    def test_a_booking_records_the_fee_as_it_stood(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        """A fee rise next month must not rewrite last month's bill."""
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            assert appointment.fee == Decimal("800")
            clinic.consultation_fee = Decimal("1200")
            clinic.save()
            appointment.refresh_from_db()
            assert appointment.fee == Decimal("800")

    def test_the_same_slot_cannot_be_sold_twice(self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a):
        with tenant_context(tenant_a):
            other = Patient.objects.create(
                tenant=tenant_a, branch=branch_a, mrn="MRN-999", full_name="Second Patient", gender="male"
            )
            services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            with pytest.raises(ValidationError):
                services.book(
                    tenant=tenant_a,
                    patient=other,
                    doctor=clinic,
                    branch=branch_a,
                    start_at=at(tomorrow, 10, 0),
                    actor=admin_a,
                )

    def test_a_slot_can_be_sold_as_many_times_as_the_cap_allows(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        """Bangladeshi OPD clinics routinely run three to a slot."""
        with tenant_context(tenant_a):
            clinic.max_per_slot = 3
            clinic.save()
            for n in range(3):
                mate = Patient.objects.create(
                    tenant=tenant_a,
                    branch=branch_a,
                    mrn=f"MRN-80{n}",
                    full_name=f"Patient {n}",
                    gender="male",
                )
                services.book(
                    tenant=tenant_a,
                    patient=mate,
                    doctor=clinic,
                    branch=branch_a,
                    start_at=at(tomorrow, 10, 0),
                    actor=admin_a,
                )
            with pytest.raises(ValidationError):
                services.book(
                    tenant=tenant_a,
                    patient=patient,
                    doctor=clinic,
                    branch=branch_a,
                    start_at=at(tomorrow, 10, 0),
                    actor=admin_a,
                )

    def test_a_time_outside_the_clinic_is_refused(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        with tenant_context(tenant_a), pytest.raises(ValidationError):
            services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 16, 0),
                actor=admin_a,
            )

    def test_a_time_in_the_past_is_refused(self, tenant_a, branch_a, clinic, patient, admin_a):
        with tenant_context(tenant_a), pytest.raises(ValidationError):
            services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(timezone.localdate() - timedelta(days=1), 10, 0),
                actor=admin_a,
            )

    def test_a_day_off_is_refused(self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a):
        with tenant_context(tenant_a):
            Leave.objects.create(tenant=tenant_a, doctor=clinic, from_date=tomorrow, to_date=tomorrow)
            with pytest.raises(ValidationError):
                services.book(
                    tenant=tenant_a,
                    patient=patient,
                    doctor=clinic,
                    branch=branch_a,
                    start_at=at(tomorrow, 10, 0),
                    actor=admin_a,
                )

    def test_the_same_patient_is_not_booked_with_one_doctor_twice_in_a_day(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        """Almost always a double-click or a second receptionist, not a real wish."""
        with tenant_context(tenant_a):
            services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            with pytest.raises(ValidationError) as exc:
                services.book(
                    tenant=tenant_a,
                    patient=patient,
                    doctor=clinic,
                    branch=branch_a,
                    start_at=at(tomorrow, 11, 0),
                    actor=admin_a,
                )
            assert "already" in " ".join(exc.value.messages).lower()

    def test_a_doctor_who_is_not_taking_appointments_is_refused(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        with tenant_context(tenant_a):
            clinic.takes_appointments = False
            clinic.save()
            with pytest.raises(ValidationError):
                services.book(
                    tenant=tenant_a,
                    patient=patient,
                    doctor=clinic,
                    branch=branch_a,
                    start_at=at(tomorrow, 10, 0),
                    actor=admin_a,
                )

    def test_a_return_inside_the_window_is_a_follow_up_and_cheaper(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        with tenant_context(tenant_a):
            first = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            first.status = AppointmentStatus.COMPLETED
            first.save()
            second = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow + timedelta(days=7), 10, 0),
                actor=admin_a,
            )
            assert second.visit_kind == VisitKind.FOLLOWUP
            assert second.fee == Decimal("500")

    def test_a_return_after_the_window_is_a_new_visit_again(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        with tenant_context(tenant_a):
            first = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            first.status = AppointmentStatus.COMPLETED
            first.save()
            later = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow + timedelta(days=40), 10, 0),
                actor=admin_a,
            )
            assert later.visit_kind == VisitKind.NEW
            assert later.fee == Decimal("800")

    def test_booking_queues_the_reminders(self, tenant_a, branch_a, clinic, patient, admin_a):
        day = timezone.localdate() + timedelta(days=5)
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(day, 10, 0),
                actor=admin_a,
            )
            channels = set(appointment.reminders.values_list("channel", flat=True))
            assert channels == {Reminder.Channel.SMS, Reminder.Channel.EMAIL}
            assert appointment.reminders.count() == 4, "a day before and two hours before, on both channels"

    def test_a_patient_with_no_contact_details_gets_no_reminder_row(
        self, tenant_a, branch_a, clinic, admin_a
    ):
        day = timezone.localdate() + timedelta(days=5)
        with tenant_context(tenant_a):
            quiet = Patient.objects.create(
                tenant=tenant_a, branch=branch_a, mrn="MRN-700", full_name="No Contact", gender="male"
            )
            appointment = services.book(
                tenant=tenant_a,
                patient=quiet,
                doctor=clinic,
                branch=branch_a,
                start_at=at(day, 10, 0),
                actor=admin_a,
            )
            assert appointment.reminders.count() == 0

    def test_a_reminder_whose_moment_has_gone_is_not_queued(self):
        """Booked for this afternoon: a "day before" reminder is already pointless."""
        soon = timezone.now() + timedelta(hours=1)
        assert default_reminder_times(soon) == []

    def test_reschedule_frees_the_old_slot_and_takes_the_new(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            services.reschedule(appointment, start_at=at(tomorrow, 11, 0), actor=admin_a)
            slots = {s.start.strftime("%H:%M"): s for s in slots_for(clinic, tomorrow, branch_a)}
            assert slots["10:00"].is_open
            assert not slots["11:00"].is_open

    def test_a_reschedule_into_a_full_slot_is_refused(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        with tenant_context(tenant_a):
            other = Patient.objects.create(
                tenant=tenant_a, branch=branch_a, mrn="MRN-901", full_name="Other One", gender="male"
            )
            mine = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            services.book(
                tenant=tenant_a,
                patient=other,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 11, 0),
                actor=admin_a,
            )
            with pytest.raises(ValidationError):
                services.reschedule(mine, start_at=at(tomorrow, 11, 0), actor=admin_a)
            mine.refresh_from_db()
            assert mine.start_at == at(tomorrow, 10, 0), "a refused move still moved it"

    def test_a_reschedule_requeues_the_reminders(self, tenant_a, branch_a, clinic, patient, admin_a):
        day = timezone.localdate() + timedelta(days=5)
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(day, 10, 0),
                actor=admin_a,
            )
            services.reschedule(appointment, start_at=at(day + timedelta(days=1), 10, 0), actor=admin_a)
            times = appointment.reminders.filter(state=Reminder.State.QUEUED).values_list(
                "send_at", flat=True
            )
            assert times and all(t < appointment.start_at for t in times)

    def test_a_cancelled_appointment_cannot_be_moved(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            services.cancel(appointment, actor=admin_a, reason="Called off")
            with pytest.raises(ValidationError):
                services.reschedule(appointment, start_at=at(tomorrow, 11, 0), actor=admin_a)

    def test_cancelling_drops_the_pending_reminders(self, tenant_a, branch_a, clinic, patient, admin_a):
        """A reminder for an appointment that is off is worse than no reminder."""
        day = timezone.localdate() + timedelta(days=5)
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(day, 10, 0),
                actor=admin_a,
            )
            services.cancel(appointment, actor=admin_a, reason="Called off")
            assert appointment.reminders.filter(state=Reminder.State.QUEUED).count() == 0
            assert appointment.reminders.filter(state=Reminder.State.SKIPPED).exists()

    def test_a_follow_up_points_back_at_the_visit_it_follows(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        with tenant_context(tenant_a):
            first = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            first.status = AppointmentStatus.COMPLETED
            first.save()
            follow = services.book_followup(
                first, start_at=at(tomorrow + timedelta(days=7), 10, 0), actor=admin_a
            )
            assert follow.follows == first
            assert follow.visit_kind == VisitKind.FOLLOWUP
            assert first.followups.count() == 1


# ----------------------------------------------------------------- queue


@pytest.mark.django_db
class TestQueue:
    def _booked(self, tenant, branch, doctor, patient, admin, hour=10):
        return services.book(
            tenant=tenant,
            patient=patient,
            doctor=doctor,
            branch=branch,
            start_at=at(timezone.localdate(), hour, 0),
            actor=admin,
            source=AppointmentSource.COUNTER,
        )

    def test_checking_in_hands_out_a_token(self, tenant_a, branch_a, clinic, patient, admin_a):
        with tenant_context(tenant_a):
            appointment = Appointment.objects.create(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(timezone.localdate(), 10, 0),
                end_at=at(timezone.localdate(), 10, 15),
                fee=Decimal("800"),
            )
            services.check_in(appointment, actor=admin_a)
            assert appointment.token_no == 1
            assert appointment.status == AppointmentStatus.CHECKED_IN
            assert appointment.checked_in_at is not None

    def test_tokens_run_in_order_through_the_day(self, tenant_a, branch_a, clinic, admin_a):
        today = timezone.localdate()
        with tenant_context(tenant_a):
            numbers = []
            for n in range(3):
                person = Patient.objects.create(
                    tenant=tenant_a, branch=branch_a, mrn=f"MRN-10{n}", full_name=f"Queue {n}", gender="male"
                )
                appointment = Appointment.objects.create(
                    tenant=tenant_a,
                    patient=person,
                    doctor=clinic,
                    branch=branch_a,
                    start_at=at(today, 10, n * 15),
                    end_at=at(today, 10, n * 15 + 15),
                    fee=Decimal("800"),
                )
                services.check_in(appointment, actor=admin_a)
                numbers.append(appointment.token_no)
            assert numbers == [1, 2, 3]

    def test_tokens_start_again_the_next_day(self, tenant_a, branch_a, clinic, patient, admin_a):
        """Token 148 on a Tuesday morning would mean nothing to anybody."""
        with tenant_context(tenant_a):
            today = Appointment.objects.create(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(timezone.localdate(), 10, 0),
                end_at=at(timezone.localdate(), 10, 15),
                fee=Decimal("800"),
            )
            services.check_in(today, actor=admin_a)
            other = Patient.objects.create(
                tenant=tenant_a, branch=branch_a, mrn="MRN-555", full_name="Next Day", gender="female"
            )
            day = timezone.localdate() + timedelta(days=1)
            tomorrow = Appointment.objects.create(
                tenant=tenant_a,
                patient=other,
                doctor=clinic,
                branch=branch_a,
                start_at=at(day, 10, 0),
                end_at=at(day, 10, 15),
                fee=Decimal("800"),
            )
            services.check_in(tomorrow, actor=admin_a)
            assert tomorrow.token_no == 1

    def test_two_doctors_number_their_own_queues(self, tenant_a, branch_a, clinic, patient, admin_a):
        from django.contrib.auth import get_user_model

        today = timezone.localdate()
        with tenant_context(tenant_a):
            second_user = get_user_model().objects.create_user(
                email="second.doc@alpha.test", password="x", full_name="Second Doc", tenant=tenant_a
            )
            second = Doctor.objects.create(tenant=tenant_a, user=second_user, code="D002")
            mine = Appointment.objects.create(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(today, 10, 0),
                end_at=at(today, 10, 15),
                fee=Decimal("800"),
            )
            other_patient = Patient.objects.create(
                tenant=tenant_a, branch=branch_a, mrn="MRN-606", full_name="Theirs", gender="male"
            )
            theirs = Appointment.objects.create(
                tenant=tenant_a,
                patient=other_patient,
                doctor=second,
                branch=branch_a,
                start_at=at(today, 10, 0),
                end_at=at(today, 10, 15),
                fee=Decimal("800"),
            )
            services.check_in(mine, actor=admin_a)
            services.check_in(theirs, actor=admin_a)
            assert mine.token_no == 1 and theirs.token_no == 1

    def test_checking_in_twice_does_not_issue_a_second_token(
        self, tenant_a, branch_a, clinic, patient, admin_a
    ):
        with tenant_context(tenant_a):
            appointment = Appointment.objects.create(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(timezone.localdate(), 10, 0),
                end_at=at(timezone.localdate(), 10, 15),
                fee=Decimal("800"),
            )
            services.check_in(appointment, actor=admin_a)
            first = appointment.token_no
            # Checking in twice is not an error, it is a double-clicked button. It
            # hands back the same token rather than scolding the front desk.
            services.check_in(appointment, actor=admin_a)
            appointment.refresh_from_db()
            assert appointment.token_no == first

    def test_the_journey_runs_in_order(self, tenant_a, branch_a, clinic, patient, admin_a):
        with tenant_context(tenant_a):
            appointment = Appointment.objects.create(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(timezone.localdate(), 10, 0),
                end_at=at(timezone.localdate(), 10, 15),
                fee=Decimal("800"),
            )
            services.check_in(appointment, actor=admin_a)
            services.call(appointment, actor=admin_a)
            assert appointment.status == AppointmentStatus.CALLED
            services.start_consultation(appointment, actor=admin_a)
            assert appointment.status == AppointmentStatus.IN_CONSULTATION
            services.complete(appointment, actor=admin_a)
            assert appointment.status == AppointmentStatus.COMPLETED
            assert appointment.completed_at is not None

    def test_a_patient_cannot_be_called_before_arriving(self, tenant_a, branch_a, clinic, patient, admin_a):
        with tenant_context(tenant_a):
            appointment = Appointment.objects.create(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(timezone.localdate(), 10, 0),
                end_at=at(timezone.localdate(), 10, 15),
                fee=Decimal("800"),
            )
            with pytest.raises(ValidationError):
                services.call(appointment, actor=admin_a)

    def test_call_next_takes_the_lowest_token_waiting(self, tenant_a, branch_a, clinic, admin_a):
        today = timezone.localdate()
        with tenant_context(tenant_a):
            made = []
            for n in range(3):
                person = Patient.objects.create(
                    tenant=tenant_a, branch=branch_a, mrn=f"MRN-20{n}", full_name=f"Waiter {n}", gender="male"
                )
                appointment = Appointment.objects.create(
                    tenant=tenant_a,
                    patient=person,
                    doctor=clinic,
                    branch=branch_a,
                    start_at=at(today, 10, n * 15),
                    end_at=at(today, 10, n * 15 + 15),
                    fee=Decimal("800"),
                )
                services.check_in(appointment, actor=admin_a)
                made.append(appointment)
            called = services.call_next(clinic, branch_a, actor=admin_a)
            assert called.pk == made[0].pk
            assert called.status == AppointmentStatus.CALLED

    def test_call_next_with_an_empty_hall_says_so_rather_than_failing(
        self, tenant_a, branch_a, clinic, admin_a
    ):
        with tenant_context(tenant_a):
            assert services.call_next(clinic, branch_a, actor=admin_a) is None

    def test_the_wait_is_measured_from_arrival_not_from_the_appointment(
        self, tenant_a, branch_a, clinic, patient, admin_a
    ):
        """What the patient experienced is the time they sat in the hall."""
        with tenant_context(tenant_a):
            appointment = Appointment.objects.create(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(timezone.localdate(), 10, 0),
                end_at=at(timezone.localdate(), 10, 15),
                fee=Decimal("800"),
                checked_in_at=timezone.now() - timedelta(minutes=40),
                called_at=timezone.now(),
            )
            assert 39 <= appointment.waited_minutes <= 41

    def test_a_no_show_is_recorded_not_deleted(self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a):
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            services.mark_no_show(appointment, actor=admin_a)
            assert appointment.status == AppointmentStatus.NO_SHOW
            assert Appointment.objects.filter(pk=appointment.pk).exists()


# ---------------------------------------------------------- waiting list


@pytest.mark.django_db
class TestWaitingList:
    def test_someone_on_the_list_can_be_booked_into_a_cancellation(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        with tenant_context(tenant_a):
            entry = services.add_to_waiting_list(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                wanted_from=tomorrow,
                actor=admin_a,
            )
            appointment = services.book_from_waiting_list(entry, start_at=at(tomorrow, 10, 0), actor=admin_a)
            entry.refresh_from_db()
            assert entry.state == WaitingListEntry.State.BOOKED
            assert entry.appointment == appointment

    def test_a_failed_booking_leaves_them_on_the_list(
        self, tenant_a, branch_a, clinic, patient, tomorrow, admin_a
    ):
        with tenant_context(tenant_a):
            other = Patient.objects.create(
                tenant=tenant_a, branch=branch_a, mrn="MRN-301", full_name="In The Way", gender="male"
            )
            services.book(
                tenant=tenant_a,
                patient=other,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            entry = services.add_to_waiting_list(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                wanted_from=tomorrow,
                actor=admin_a,
            )
            with pytest.raises(ValidationError):
                services.book_from_waiting_list(entry, start_at=at(tomorrow, 10, 0), actor=admin_a)
            entry.refresh_from_db()
            assert entry.state == WaitingListEntry.State.WAITING


# --------------------------------------------------------------- screens


@pytest.mark.django_db
class TestScreens:
    def test_every_appointment_page_opens(
        self, client, admin_a, tenant_a, branch_a, clinic, patient, tomorrow
    ):
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
        client.force_login(admin_a)
        for name, kwargs in [
            ("appointments:list", {}),
            ("appointments:book", {}),
            ("appointments:calendar", {}),
            ("appointments:queue", {}),
            ("appointments:board", {}),
            ("appointments:waiting_list", {}),
            ("appointments:detail", {"pk": appointment.pk}),
            ("appointments:doctor_day", {"pk": clinic.pk}),
        ]:
            response = client.get(reverse(name, kwargs=kwargs))
            assert response.status_code == 200, f"{name} returned {response.status_code}"

    def test_every_json_feed_answers(self, client, admin_a, tenant_a, branch_a, clinic):
        client.force_login(admin_a)
        today = timezone.localdate()
        for name, params in [
            ("appointments:data", {"draw": 1}),
            ("appointments:slots", {"doctor": clinic.pk, "day": today.isoformat()}),
            ("appointments:next_free", {"doctor": clinic.pk}),
            ("appointments:calendar_feed", {"start": today.isoformat(), "end": today.isoformat()}),
            ("appointments:calendar_resources", {}),
            ("appointments:board_feed", {}),
        ]:
            response = client.get(reverse(name), params)
            assert response.status_code == 200, f"{name} returned {response.status_code}"
            assert response["Content-Type"].startswith("application/json")

    def test_booking_through_the_screen_works(
        self, client, admin_a, tenant_a, branch_a, clinic, patient, tomorrow
    ):
        client.force_login(admin_a)
        response = client.post(
            reverse("appointments:book"),
            {
                "patient": patient.pk,
                "doctor": clinic.pk,
                "branch": branch_a.pk,
                "start_at": at(tomorrow, 10, 0).isoformat(),
                "source": AppointmentSource.COUNTER,
                "reason": "Fever for three days",
            },
        )
        assert response.status_code == 302
        with tenant_context(tenant_a):
            assert Appointment.objects.count() == 1

    def test_the_screen_refuses_a_time_that_is_not_a_slot(
        self, client, admin_a, tenant_a, branch_a, clinic, patient, tomorrow
    ):
        """The form does not trust the time it is given; the engine checks it."""
        client.force_login(admin_a)
        response = client.post(
            reverse("appointments:book"),
            {
                "patient": patient.pk,
                "doctor": clinic.pk,
                "branch": branch_a.pk,
                "start_at": at(tomorrow, 12, 7).isoformat(),
                "source": AppointmentSource.COUNTER,
            },
        )
        assert response.status_code == 200
        with tenant_context(tenant_a):
            assert Appointment.objects.count() == 0

    def test_a_drag_to_reschedule_answers_json(
        self, client, admin_a, tenant_a, branch_a, clinic, patient, tomorrow
    ):
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
        client.force_login(admin_a)
        response = client.post(
            reverse("appointments:reschedule", kwargs={"pk": appointment.pk}),
            {"start_at": at(tomorrow, 11, 0).isoformat(), "reason": "dragged"},
            headers={"x-requested-with": "XMLHttpRequest"},
        )
        assert response.status_code == 200
        assert response.json()["ok"] is True

    def test_a_refused_drag_says_why(self, client, admin_a, tenant_a, branch_a, clinic, patient, tomorrow):
        """The calendar has to put the event back, and tell the user what happened."""
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
        client.force_login(admin_a)
        response = client.post(
            reverse("appointments:reschedule", kwargs={"pk": appointment.pk}),
            {"start_at": at(tomorrow, 18, 0).isoformat(), "reason": "dragged"},
            headers={"x-requested-with": "XMLHttpRequest"},
        )
        assert response.status_code == 400
        assert response.json()["ok"] is False
        assert response.json()["error"]

    def test_the_queue_buttons_move_a_patient_along(
        self, client, admin_a, tenant_a, branch_a, clinic, patient
    ):
        with tenant_context(tenant_a):
            appointment = Appointment.objects.create(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(timezone.localdate(), 10, 0),
                end_at=at(timezone.localdate(), 10, 15),
                fee=Decimal("800"),
            )
        client.force_login(admin_a)
        response = client.post(
            reverse("appointments:queue_action", kwargs={"pk": appointment.pk, "action": "check-in"})
        )
        assert response.status_code == 302
        appointment.refresh_from_db()
        assert appointment.status == AppointmentStatus.CHECKED_IN

    def test_an_invented_queue_action_is_not_a_route_in(
        self, client, admin_a, tenant_a, branch_a, clinic, patient, tomorrow
    ):
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
        client.force_login(admin_a)
        response = client.post(
            reverse("appointments:queue_action", kwargs={"pk": appointment.pk, "action": "discharge"})
        )
        assert response.status_code == 404

    def test_the_hall_board_gives_tokens_but_not_the_reason_for_the_visit(
        self, client, admin_a, tenant_a, branch_a, clinic, patient
    ):
        """It hangs on a wall. Everyone in the room can read it."""
        with tenant_context(tenant_a):
            appointment = Appointment.objects.create(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(timezone.localdate(), 10, 0),
                end_at=at(timezone.localdate(), 10, 15),
                fee=Decimal("800"),
                reason="HIV test result",
            )
            services.check_in(appointment, actor=admin_a)
            services.call(appointment, actor=admin_a)
        client.force_login(admin_a)
        body = client.get(reverse("appointments:board_feed")).content.decode()
        assert "HIV" not in body
        assert patient.mrn not in body
        assert "Rahima" in body, "the board has to show enough to know you are next"
        assert "Khatun" not in body, "the full name does not belong on a wall"

    def test_one_hospital_cannot_open_anothers_appointment(
        self, client, admin_a, tenant_a, tenant_b, branch_b, user_b
    ):
        with tenant_context(tenant_b):
            doctor = Doctor.objects.create(tenant=tenant_b, user=user_b, code="BX")
            their_patient = Patient.objects.create(
                tenant=tenant_b, branch=branch_b, mrn="MRN-B1", full_name="Theirs Entirely", gender="male"
            )
            theirs = Appointment.objects.create(
                tenant=tenant_b,
                patient=their_patient,
                doctor=doctor,
                branch=branch_b,
                start_at=at(timezone.localdate() + timedelta(days=1), 10, 0),
                end_at=at(timezone.localdate() + timedelta(days=1), 10, 15),
                fee=Decimal("0"),
            )
        client.force_login(admin_a)
        assert client.get(reverse("appointments:detail", kwargs={"pk": theirs.pk})).status_code == 404

    def test_someone_without_the_permission_is_refused(self, client, tenant_a, branch_a):
        from django.contrib.auth import get_user_model

        with tenant_context(tenant_a):
            cleaner = get_user_model().objects.create_user(
                email="cleaner@alpha.test", password="x", full_name="Cleaner", tenant=tenant_a
            )
        client.force_login(cleaner)
        assert client.get(reverse("appointments:queue")).status_code == 403
        assert client.get(reverse("appointments:board")).status_code == 403

    def test_the_timeline_shows_appointments(
        self, client, admin_a, tenant_a, branch_a, clinic, patient, tomorrow
    ):
        """Phase 7's registry, filled in by Phase 9 without either importing the other."""
        from apps.patients.timeline import build

        with tenant_context(tenant_a):
            services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(tomorrow, 10, 0),
                actor=admin_a,
            )
            events, problems = build(patient, admin_a)
            assert not problems
            assert any(e.kind == "appointment" for e in events)


# ------------------------------------------------------------- reminders


@pytest.mark.django_db
class TestReminderCommand:
    def test_what_has_no_gateway_is_not_called_sent(  # noqa: PLR0913
        self, tenant_a, branch_a, clinic, patient, admin_a, settings, mailoutbox
    ):
        from django.core.management import call_command

        settings.REMINDER_BACKEND = ""
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(timezone.localdate() + timedelta(days=5), 10, 0),
                actor=admin_a,
            )
            bring_due(appointment)
        call_command("send_appointment_reminders", "--slug", tenant_a.slug)
        with tenant_context(tenant_a):
            assert appointment.reminders.filter(state=Reminder.State.SENT, channel="email").count() == 2
            texts = appointment.reminders.filter(state=Reminder.State.FAILED, channel="sms")
            assert [row.error for row in texts] == ["No gateway is set up for it."] * 2
        # The booking itself waits for `send_messages`.
        assert len(mailoutbox) == 2 and "has an appointment with" in mailoutbox[-1].body

    def test_a_dry_run_changes_nothing(self, tenant_a, branch_a, clinic, patient, admin_a, settings):
        from django.core.management import call_command

        settings.REMINDER_BACKEND = ""
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(timezone.localdate() + timedelta(days=5), 10, 0),
                actor=admin_a,
            )
            bring_due(appointment)
        call_command("send_appointment_reminders", "--slug", tenant_a.slug, "--dry-run")
        with tenant_context(tenant_a):
            assert appointment.reminders.filter(state=Reminder.State.QUEUED).count() == 4

    def test_a_reminder_not_yet_due_is_left_alone(
        self, tenant_a, branch_a, clinic, patient, admin_a, settings
    ):
        from django.core.management import call_command

        settings.REMINDER_BACKEND = ""
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(timezone.localdate() + timedelta(days=5), 10, 0),
                actor=admin_a,
            )
        call_command("send_appointment_reminders", "--slug", tenant_a.slug)
        with tenant_context(tenant_a):
            assert appointment.reminders.filter(state=Reminder.State.QUEUED).count() == 4

    def test_the_message_names_the_hospital_the_doctor_and_the_time(
        self, tenant_a, branch_a, clinic, patient, admin_a
    ):
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(timezone.localdate() + timedelta(days=5), 10, 0),
                actor=admin_a,
            )
            body = services.reminder_body(appointment)
            assert clinic.display_name in body
            assert tenant_a.name in body
            assert "10:00" in body

    def test_one_hospitals_reminders_are_not_sent_from_anothers_run(
        self, tenant_a, tenant_b, branch_a, clinic, patient, admin_a, settings
    ):
        from django.core.management import call_command

        settings.REMINDER_BACKEND = ""
        with tenant_context(tenant_a):
            appointment = services.book(
                tenant=tenant_a,
                patient=patient,
                doctor=clinic,
                branch=branch_a,
                start_at=at(timezone.localdate() + timedelta(days=5), 10, 0),
                actor=admin_a,
            )
            bring_due(appointment)
        call_command("send_appointment_reminders", "--slug", tenant_b.slug)
        with tenant_context(tenant_a):
            assert appointment.reminders.filter(state=Reminder.State.QUEUED).count() == 4
