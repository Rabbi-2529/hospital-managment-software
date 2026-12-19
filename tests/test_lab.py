"""Phase 11 -- the test catalogue, reference ranges and the laboratory workflow."""

from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

import pytest

from apps.core.tenancy import tenant_context
from apps.lab import services
from apps.lab.models import (
    LabOrder,
    LabParameter,
    LabReferenceRange,
    LabResult,
    LabResultHistory,
    LabSection,
    LabTest,
    OrderStatus,
    Urgency,
    parse_number,
)
from apps.staff.models import Doctor

# --------------------------------------------------------------- fixtures


@pytest.fixture
def section(tenant_a):
    with tenant_context(tenant_a):
        return LabSection.objects.create(tenant=tenant_a, name="Haematology", code="HAEM")


@pytest.fixture
def cbc(tenant_a, section):
    """A complete blood count: a heading, three parameters, graded ranges."""
    with tenant_context(tenant_a):
        test = LabTest.objects.create(
            tenant=tenant_a,
            name="Complete Blood Count",
            short_name="CBC",
            code="CBC",
            section=section,
            specimen="blood",
            container="EDTA",
            turnaround_hours=4,
        )
        heading = LabParameter.objects.create(
            tenant=tenant_a, test=test, name="Red cell series", is_heading=True, position=0
        )
        haemoglobin = LabParameter.objects.create(
            tenant=tenant_a,
            test=test,
            name="Haemoglobin",
            unit="g/dL",
            decimals=1,
            position=1,
        )
        platelets = LabParameter.objects.create(
            tenant=tenant_a,
            test=test,
            name="Platelet count",
            unit="/cumm",
            decimals=0,
            position=2,
        )
        # Women and men have different haemoglobin ranges, and a general pair sits
        # underneath both for anyone the first two do not describe.
        LabReferenceRange.objects.create(
            tenant=tenant_a,
            parameter=haemoglobin,
            low=Decimal("11"),
            high=Decimal("18"),
        )
        LabReferenceRange.objects.create(
            tenant=tenant_a,
            parameter=haemoglobin,
            sex="female",
            low=Decimal("12"),
            high=Decimal("15"),
            critical_low=Decimal("7"),
            critical_high=Decimal("20"),
        )
        LabReferenceRange.objects.create(
            tenant=tenant_a,
            parameter=haemoglobin,
            sex="male",
            low=Decimal("13"),
            high=Decimal("17"),
        )
        LabReferenceRange.objects.create(
            tenant=tenant_a,
            parameter=platelets,
            low=Decimal("150000"),
            high=Decimal("450000"),
            critical_low=Decimal("20000"),
        )
        test.heading = heading
        return test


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
            date_of_birth=timezone.localdate().replace(year=timezone.localdate().year - 34),
        )


@pytest.fixture
def order(tenant_a, branch_a, patient, cbc, admin_a):
    with tenant_context(tenant_a):
        return services.place_order(
            tenant=tenant_a, patient=patient, branch=branch_a, tests=[cbc], actor=admin_a
        )


def enter(order, cbc, values, actor=None):
    """Type values in by parameter name, the way a screen does by id."""
    by_name = {p.name: p.pk for p in cbc.parameters.all()}
    return services.enter_results(
        order, {by_name[name]: value for name, value in values.items()}, actor=actor
    )


# ------------------------------------------------------- reference ranges


@pytest.mark.django_db
def test_the_narrowest_matching_range_wins(tenant_a, cbc):
    """A range naming a sex beats a general one; the patient's own is used."""
    with tenant_context(tenant_a):
        haemoglobin = cbc.parameters.get(name="Haemoglobin")
        female = haemoglobin.range_for(sex="female", age_years=34)
        male = haemoglobin.range_for(sex="male", age_years=34)
        unknown = haemoglobin.range_for(sex="", age_years=34)

        assert (female.low, female.high) == (Decimal("12"), Decimal("15"))
        assert (male.low, male.high) == (Decimal("13"), Decimal("17"))
        assert (unknown.low, unknown.high) == (Decimal("11"), Decimal("18"))


@pytest.mark.django_db
def test_a_tighter_age_window_beats_a_wider_one(tenant_a, cbc):
    with tenant_context(tenant_a):
        haemoglobin = cbc.parameters.get(name="Haemoglobin")
        LabReferenceRange.objects.create(
            tenant=tenant_a,
            parameter=haemoglobin,
            sex="female",
            min_age_years=0,
            max_age_years=1,
            low=Decimal("14"),
            high=Decimal("22"),
        )
        newborn = haemoglobin.range_for(sex="female", age_years=0)
        adult = haemoglobin.range_for(sex="female", age_years=34)
        assert newborn.low == Decimal("14")
        assert adult.low == Decimal("12")


@pytest.mark.django_db
def test_a_range_flags_high_low_and_critical(tenant_a, cbc):
    with tenant_context(tenant_a):
        haemoglobin = cbc.parameters.get(name="Haemoglobin")
        female = haemoglobin.range_for(sex="female", age_years=34)
        assert female.flag_for(Decimal("13")) == ""
        assert female.flag_for(Decimal("16")) == "H"
        assert female.flag_for(Decimal("10")) == "L"
        assert female.flag_for(Decimal("6")) == "LL"
        assert female.flag_for(Decimal("21")) == "HH"


@pytest.mark.django_db
def test_a_range_prints_the_way_a_report_reads(tenant_a, cbc):
    with tenant_context(tenant_a):
        haemoglobin = cbc.parameters.get(name="Haemoglobin")
        assert "12" in haemoglobin.range_for(sex="female", age_years=34).printed


# ------------------------------------------------------------- the order


@pytest.mark.django_db
def test_an_order_needs_at_least_one_test(tenant_a, branch_a, patient, admin_a):
    with tenant_context(tenant_a):
        with pytest.raises(services.LabError):
            services.place_order(tenant=tenant_a, patient=patient, branch=branch_a, tests=[], actor=admin_a)


@pytest.mark.django_db
def test_an_order_records_the_patients_age_when_it_was_taken(tenant_a, order):
    """Ranges are age-dependent, so the age at order time is part of the record --
    a report reprinted in ten years must not be judged against a 44-year-old's range."""
    with tenant_context(tenant_a):
        assert order.patient_age_years == 34


@pytest.mark.django_db
def test_an_order_promises_a_time(tenant_a, order, cbc):
    with tenant_context(tenant_a):
        assert order.due_at is not None
        assert order.due_at > order.ordered_at


@pytest.mark.django_db
def test_a_package_expands_into_its_tests(tenant_a, branch_a, patient, cbc, admin_a):
    from apps.lab.models import LabPackage

    with tenant_context(tenant_a):
        other = LabTest.objects.create(tenant=tenant_a, name="ESR", code="ESR")
        package = LabPackage.objects.create(tenant=tenant_a, name="Fever screen", code="FS")
        package.tests.set([cbc, other])
        placed = services.place_order(
            tenant=tenant_a,
            patient=patient,
            branch=branch_a,
            tests=[],
            packages=[package],
            actor=admin_a,
        )
        assert placed.items.count() == 2


@pytest.mark.django_db
def test_the_same_test_twice_is_charged_once(tenant_a, branch_a, patient, cbc, admin_a):
    with tenant_context(tenant_a):
        placed = services.place_order(
            tenant=tenant_a,
            patient=patient,
            branch=branch_a,
            tests=[cbc, cbc],
            actor=admin_a,
        )
        assert placed.items.count() == 1


# ------------------------------------------------------------ the sample


@pytest.mark.django_db
def test_collecting_a_sample_starts_the_clock(tenant_a, order, admin_a):
    """Turnaround is measured from collection, not from ordering: a sample taken
    four hours late is not the laboratory's delay."""
    with tenant_context(tenant_a):
        sample = services.collect_sample(order, actor=admin_a)
        order.refresh_from_db()
        assert sample.barcode
        assert order.status == OrderStatus.COLLECTED
        assert order.collected_at is not None


@pytest.mark.django_db
def test_a_barcode_is_unique_within_a_hospital(tenant_a, branch_a, patient, cbc, admin_a):
    with tenant_context(tenant_a):
        first = services.place_order(
            tenant=tenant_a, patient=patient, branch=branch_a, tests=[cbc], actor=admin_a
        )
        second = services.place_order(
            tenant=tenant_a, patient=patient, branch=branch_a, tests=[cbc], actor=admin_a
        )
        a = services.collect_sample(first, actor=admin_a)
        b = services.collect_sample(second, actor=admin_a)
        assert a.barcode != b.barcode


@pytest.mark.django_db
def test_rejecting_a_sample_sends_the_order_back_for_another(tenant_a, order, admin_a):
    with tenant_context(tenant_a):
        sample = services.collect_sample(order, actor=admin_a)
        services.reject_sample(sample, reason="Haemolysed", actor=admin_a)
        order.refresh_from_db()
        sample.refresh_from_db()
        assert sample.is_rejected
        assert sample.rejection_reason == "Haemolysed"
        assert order.status == OrderStatus.ORDERED


@pytest.mark.django_db
def test_a_rejection_needs_a_reason(tenant_a, order, admin_a):
    with tenant_context(tenant_a):
        sample = services.collect_sample(order, actor=admin_a)
        with pytest.raises(services.LabError):
            services.reject_sample(sample, reason="", actor=admin_a)


# ------------------------------------------------------------- results


@pytest.mark.django_db
def test_entering_a_result_flags_it_against_this_patients_range(tenant_a, order, cbc, admin_a):
    """10.2 g/dL is low for a 34-year-old woman and normal for nobody here: the
    range used is hers, not a general one."""
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "10.2", "Platelet count": "250000"}, actor=admin_a)
        haemoglobin = LabResult.objects.get(order=order, parameter__name="Haemoglobin")
        platelets = LabResult.objects.get(order=order, parameter__name="Platelet count")
        assert haemoglobin.flag == "L"
        assert platelets.flag == ""


@pytest.mark.django_db
def test_a_result_copies_the_range_it_was_judged_against(tenant_a, order, cbc, admin_a):
    """Edit the catalogue next year and an old report must still show the range it
    was read against at the time."""
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "13"}, actor=admin_a)
        result = LabResult.objects.get(order=order, parameter__name="Haemoglobin")
        assert result.range_low == Decimal("12")
        assert result.range_high == Decimal("15")

        reference = cbc.parameters.get(name="Haemoglobin").ranges.filter(sex="female").get()
        reference.low = Decimal("1")
        reference.high = Decimal("2")
        reference.save()
        result.refresh_from_db()
        assert result.range_low == Decimal("12")


@pytest.mark.django_db
def test_a_critical_value_is_marked_as_critical(tenant_a, order, cbc, admin_a):
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "6.1"}, actor=admin_a)
        result = LabResult.objects.get(order=order, parameter__name="Haemoglobin")
        assert result.flag == "LL"
        assert result.is_critical
        order.refresh_from_db()
        assert order.has_critical


@pytest.mark.django_db
def test_who_was_telephoned_about_a_critical_value_is_recorded(tenant_a, order, cbc, admin_a):
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "6.1"}, actor=admin_a)
        result = LabResult.objects.get(order=order, parameter__name="Haemoglobin")
        services.record_critical_call(result, told_to="Dr Karim, by phone", actor=admin_a)
        result.refresh_from_db()
        assert result.critical_told_to == "Dr Karim, by phone"
        assert result.critical_told_at is not None


@pytest.mark.django_db
def test_a_heading_holds_no_result(tenant_a, order, cbc, admin_a):
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        heading = cbc.parameters.get(is_heading=True)
        services.enter_results(order, {heading.pk: "nonsense"}, actor=admin_a)
        assert not LabResult.objects.filter(order=order, parameter=heading).exists()


@pytest.mark.django_db
def test_a_value_below_the_detection_limit_keeps_its_sign(tenant_a, order, cbc, admin_a):
    """ "<0.01" is a result, not a number -- storing 0.01 would be a lie and
    storing nothing would lose it."""
    number, text = parse_number("<0.01")
    # The sign is kept for the report; the number behind it is still usable, so a
    # TSH under the detection limit is flagged low rather than silently unflagged.
    assert text == "<0.01"
    assert number == Decimal("0.01")

    # A European decimal comma, which hospital keyboards produce by accident.
    number, text = parse_number("12,5")
    assert number == Decimal("12.5")

    # Words the laboratory reports instead of a number keep no number at all.
    assert parse_number("NaN") == (None, "NaN")
    number, text = parse_number("Not detected")
    assert number is None
    assert text == "Not detected"


# --------------------------------------------------- verification and release


@pytest.mark.django_db
def test_results_cannot_be_verified_before_they_are_entered(tenant_a, order, admin_a):
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        with pytest.raises(services.LabError):
            services.verify(order, actor=admin_a)


@pytest.mark.django_db
def test_a_half_entered_order_cannot_be_verified(tenant_a, order, cbc, admin_a):
    """Platelets left blank: verifying would release a report with a hole in it."""
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "13"}, actor=admin_a)
        with pytest.raises(services.LabError):
            services.verify(order, actor=admin_a)


@pytest.mark.django_db
def test_a_report_cannot_be_released_before_it_is_verified(tenant_a, order, cbc, admin_a):
    """The two-step is the whole safety property: entering a value and signing it
    off are two acts."""
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "13", "Platelet count": "250000"}, actor=admin_a)
        with pytest.raises(services.LabError):
            services.release(order, actor=admin_a)


@pytest.mark.django_db
def test_the_whole_run_from_order_to_release(tenant_a, order, cbc, admin_a):
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "13", "Platelet count": "250000"}, actor=admin_a)
        order.refresh_from_db()
        assert order.status == OrderStatus.ENTERED

        services.verify(order, actor=admin_a)
        order.refresh_from_db()
        assert order.status == OrderStatus.VERIFIED
        assert all(r.verified_at is not None for r in order.results.all())

        services.release(order, actor=admin_a)
        order.refresh_from_db()
        assert order.status == OrderStatus.RELEASED
        assert order.released_at is not None
        assert order.turnaround_hours is not None


@pytest.mark.django_db
def test_a_released_result_is_amended_never_edited(tenant_a, order, cbc, admin_a):
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "13", "Platelet count": "250000"}, actor=admin_a)
        services.verify(order, actor=admin_a)
        services.release(order, actor=admin_a)

        with pytest.raises(services.LabError):
            enter(order, cbc, {"Haemoglobin": "9"}, actor=admin_a)

        result = LabResult.objects.get(order=order, parameter__name="Haemoglobin")
        services.amend_result(result, value="9", reason="Transcription error", actor=admin_a)
        result.refresh_from_db()
        assert result.display_value == "9.0"
        assert result.flag == "L"
        history = LabResultHistory.objects.get(result=result)
        assert history.value == "13.0"
        assert history.reason == "Transcription error"


@pytest.mark.django_db
def test_an_amendment_needs_a_reason(tenant_a, order, cbc, admin_a):
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "13", "Platelet count": "250000"}, actor=admin_a)
        services.verify(order, actor=admin_a)
        services.release(order, actor=admin_a)
        result = LabResult.objects.get(order=order, parameter__name="Haemoglobin")
        with pytest.raises(services.LabError):
            services.amend_result(result, value="9", reason="", actor=admin_a)


@pytest.mark.django_db
def test_releasing_gives_the_report_a_verification_token(tenant_a, order):
    with tenant_context(tenant_a):
        assert order.verify_token
        assert len(order.verify_token) >= 16


# ---------------------------------------------------------- the EMR hook


@pytest.mark.django_db
def test_investigations_ordered_in_a_note_become_a_lab_order(
    tenant_a, branch_a, patient, cbc, admin_a, user_a
):
    from apps.emr import services as emr_services
    from apps.emr.models import Investigation, InvestigationStatus

    with tenant_context(tenant_a):
        doctor = Doctor.objects.create(
            tenant=tenant_a, user=user_a, code="D001", consultation_fee=Decimal("800")
        )
        note = emr_services.start_consultation(
            tenant=tenant_a, patient=patient, doctor=doctor, branch=branch_a, actor=admin_a
        )
        emr_services.set_investigations(note, [{"lab_test": cbc, "urgency": "urgent"}], actor=admin_a)
        placed = services.order_from_investigations(
            note, list(Investigation.objects.filter(consultation=note)), actor=admin_a
        )
        assert placed.items.count() == 1
        assert placed.urgency == Urgency.URGENT
        investigation = Investigation.objects.get(consultation=note)
        assert investigation.lab_order_id == placed.pk
        assert investigation.status == InvestigationStatus.SENT


@pytest.mark.django_db
def test_releasing_marks_the_investigation_done(tenant_a, branch_a, patient, cbc, admin_a, user_a):
    from apps.emr import services as emr_services
    from apps.emr.models import Investigation, InvestigationStatus

    with tenant_context(tenant_a):
        doctor = Doctor.objects.create(
            tenant=tenant_a, user=user_a, code="D001", consultation_fee=Decimal("800")
        )
        note = emr_services.start_consultation(
            tenant=tenant_a, patient=patient, doctor=doctor, branch=branch_a, actor=admin_a
        )
        emr_services.set_investigations(note, [{"lab_test": cbc}], actor=admin_a)
        placed = services.order_from_investigations(
            note, list(Investigation.objects.filter(consultation=note)), actor=admin_a
        )
        services.collect_sample(placed, actor=admin_a)
        enter(placed, cbc, {"Haemoglobin": "13", "Platelet count": "250000"}, actor=admin_a)
        services.verify(placed, actor=admin_a)
        services.release(placed, actor=admin_a)
        investigation = Investigation.objects.get(consultation=note)
        assert investigation.status == InvestigationStatus.DONE


# --------------------------------------------------------------- trends


@pytest.mark.django_db
def test_the_same_parameter_over_time_reads_as_a_series(tenant_a, branch_a, patient, cbc, admin_a):
    with tenant_context(tenant_a):
        for value in ("13", "11.5", "10"):
            placed = services.place_order(
                tenant=tenant_a, patient=patient, branch=branch_a, tests=[cbc], actor=admin_a
            )
            services.collect_sample(placed, actor=admin_a)
            enter(placed, cbc, {"Haemoglobin": value, "Platelet count": "250000"}, actor=admin_a)
            services.verify(placed, actor=admin_a)
            services.release(placed, actor=admin_a)

        haemoglobin = cbc.parameters.get(name="Haemoglobin")
        series = services.history_for(patient, haemoglobin)
        assert len(series) == 3
        # Oldest first, so a line chart reads left to right.
        assert [row.display_value for row in series] == ["13.0", "11.5", "10.0"]


@pytest.mark.django_db
def test_an_unreleased_result_stays_out_of_the_trend(tenant_a, branch_a, patient, cbc, order, admin_a):
    """Verified is not released: a doctor must not see a number through the back
    door of a chart before the laboratory has sent it out."""
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "13", "Platelet count": "250000"}, actor=admin_a)
        services.verify(order, actor=admin_a)
        haemoglobin = cbc.parameters.get(name="Haemoglobin")
        assert services.history_for(patient, haemoglobin) == []


# -------------------------------------------------------------- tenancy


@pytest.mark.django_db
def test_one_hospitals_lab_orders_are_invisible_to_another(tenant_a, tenant_b, order):
    with tenant_context(tenant_b):
        assert LabOrder.objects.count() == 0
    with tenant_context(tenant_a):
        assert LabOrder.objects.count() == 1


@pytest.mark.django_db
def test_the_public_check_resolves_one_hospital_and_stays_in_it(
    client, tenant_a, tenant_b, order, cbc, admin_a
):
    """The QR carries the hospital, so this never reaches across tenants -- and it
    shows no results, only that the report is real."""
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "13", "Platelet count": "250000"}, actor=admin_a)
        services.verify(order, actor=admin_a)
        services.release(order, actor=admin_a)
        order.refresh_from_db()
        token = order.verify_token

    good = client.get(reverse("lab:verify", kwargs={"slug": tenant_a.slug, "token": token}))
    assert good.status_code == 200
    body = good.content.decode()
    assert order.number in body
    assert "13.0" not in body, "a public page must not show the result itself"
    assert "Rahima Khatun" not in body, "a public page must not name the patient"

    # The same token under another hospital's slug is not that hospital's report.
    wrong = client.get(reverse("lab:verify", kwargs={"slug": tenant_b.slug, "token": token}))
    assert wrong.status_code == 200
    assert order.number not in wrong.content.decode()


@pytest.mark.django_db
def test_an_unreleased_report_does_not_verify(client, tenant_a, order):
    with tenant_context(tenant_a):
        token = order.verify_token
    response = client.get(reverse("lab:verify", kwargs={"slug": tenant_a.slug, "token": token}))
    assert response.status_code == 200
    assert order.number not in response.content.decode()


# --------------------------------------------------------------- screens


@pytest.mark.django_db
def test_every_laboratory_screen_renders(client, tenant_a, admin_a, order, cbc, patient, section):
    client.force_login(admin_a)
    with tenant_context(tenant_a):
        sample = services.collect_sample(order, actor=admin_a)
    for name, kwargs in [
        ("lab:worklist", {}),
        ("lab:catalogue", {}),
        ("lab:order_list", {}),
        ("lab:order_add", {}),
        ("lab:turnaround", {}),
        ("lab:test_detail", {"pk": cbc.pk}),
        ("lab:test_edit", {"pk": cbc.pk}),
        ("lab:order_detail", {"pk": order.pk}),
        ("lab:report", {"pk": order.pk}),
        ("lab:sample_label", {"pk": sample.pk}),
        ("lab:patient", {"patient_pk": patient.pk}),
    ]:
        response = client.get(reverse(name, kwargs=kwargs))
        assert response.status_code == 200, f"{name} returned {response.status_code}"


@pytest.mark.django_db
def test_the_qr_is_drawn_here_and_not_fetched_from_a_qr_service(client, tenant_a, admin_a, order):
    """A QR service would be handed a live verification token and the hospital's
    own domain every time somebody printed a report."""
    client.force_login(admin_a)
    response = client.get(reverse("lab:order_qr", kwargs={"pk": order.pk}))
    assert response.status_code == 200
    assert response["Content-Type"] == "image/svg+xml"
    assert b"<svg" in response.content

    report = client.get(reverse("lab:report", kwargs={"pk": order.pk}))
    assert b"qrserver" not in report.content
    assert b"chart.googleapis" not in report.content


@pytest.mark.django_db
def test_entering_results_through_the_screen(client, tenant_a, admin_a, order, cbc):
    client.force_login(admin_a)
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        by_name = {p.name: p.pk for p in cbc.parameters.all()}
    response = client.post(
        reverse("lab:enter_results", kwargs={"pk": order.pk}),
        {
            f"p_{by_name['Haemoglobin']}": "10.2",
            f"p_{by_name['Platelet count']}": "250000",
        },
    )
    assert response.status_code in (200, 302)
    with tenant_context(tenant_a):
        result = LabResult.objects.get(order=order, parameter__name="Haemoglobin")
        assert result.flag == "L"


# -------------------------------------------------------------- barcodes


def test_the_code_128_table_is_well_formed():
    """Every symbol is eleven modules and unlike every other; the stop is thirteen."""
    from apps.lab.barcode import PATTERNS

    assert len(PATTERNS) == 107 == len(set(PATTERNS))
    assert all(sum(map(int, p)) == 11 for p in PATTERNS[:-1])
    assert all(sum(map(int, p[::2])) % 2 == 0 for p in PATTERNS[:-1])
    assert sum(map(int, PATTERNS[-1])) == 13


def test_a_barcode_decodes_back_to_its_text():
    """Read the bars off the SVG the way a scanner would, checksum included."""
    import re

    from apps.lab.barcode import PATTERNS, svg

    drawn = [
        (int(x), int(w)) for x, w in re.findall(r'<rect x="(\d+)" y="0" width="(\d+)"', svg("LAB-000042"))
    ]
    widths = []
    for index, (x, width) in enumerate(drawn):
        widths.append(width)
        if index + 1 < len(drawn):
            widths.append(drawn[index + 1][0] - x - width)
    stop, body = widths[-7:], widths[:-7]
    assert "".join(map(str, stop)) == PATTERNS[106]
    values = [PATTERNS.index("".join(map(str, body[i : i + 6]))) for i in range(0, len(body), 6)]
    start, *data, check = values
    assert start == 104
    assert "".join(chr(v + 32) for v in data) == "LAB-000042"
    assert (start + sum(i * v for i, v in enumerate(data, 1))) % 103 == check


# ------------------------------------------ what the bench must not be able to do


@pytest.mark.django_db
def test_no_result_without_a_sample(tenant_a, order, cbc, admin_a):
    with tenant_context(tenant_a):
        with pytest.raises(services.LabError):
            enter(order, cbc, {"Haemoglobin": "13"}, actor=admin_a)


@pytest.mark.django_db
def test_changing_a_verified_value_undoes_the_verification(tenant_a, order, cbc, admin_a):
    """Otherwise a number no pathologist has seen goes out under their name."""
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "13", "Platelet count": "250000"}, actor=admin_a)
        services.verify(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "3"}, actor=admin_a)
        order.refresh_from_db()
        assert order.status == OrderStatus.ENTERED
        assert not order.results.filter(verified_at__isnull=False).exists()
        with pytest.raises(services.LabError):
            services.release(order, actor=admin_a)


@pytest.mark.django_db
def test_saving_a_verified_order_unchanged_keeps_it_verified(tenant_a, order, cbc, admin_a):
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        values = {"Haemoglobin": "13", "Platelet count": "250000"}
        enter(order, cbc, values, actor=admin_a)
        services.verify(order, actor=admin_a)
        enter(order, cbc, values, actor=admin_a)
        order.refresh_from_db()
        assert order.status == OrderStatus.VERIFIED


@pytest.mark.django_db
def test_a_box_left_blank_is_a_missing_result(tenant_a, order, cbc, admin_a):
    """The form posts every box, blank ones included."""
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "13", "Platelet count": ""}, actor=admin_a)
        with pytest.raises(services.LabError):
            services.verify(order, actor=admin_a)


@pytest.mark.django_db
def test_values_from_a_rejected_sample_do_not_survive_it(tenant_a, order, cbc, admin_a):
    with tenant_context(tenant_a):
        sample = services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "13", "Platelet count": "250000"}, actor=admin_a)
        services.reject_sample(sample, reason="Haemolysed", actor=admin_a)
        assert not LabResult.objects.filter(order=order).exists()


@pytest.mark.django_db
def test_documents_say_what_they_are(tenant_a, order, admin_a):
    """A tube, an order and a note all numbered 000001 is a mix-up waiting."""
    with tenant_context(tenant_a):
        sample = services.collect_sample(order, actor=admin_a)
        assert order.number.startswith("LAB-")
        assert sample.barcode.startswith("S-")


@pytest.mark.django_db
def test_a_result_below_the_limit_prints_with_its_sign(tenant_a, order, cbc, admin_a):
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "<0.5"}, actor=admin_a)
        result = LabResult.objects.get(order=order, parameter__name="Haemoglobin")
        assert result.display_value == "<0.5"
        assert result.flag == "LL"


@pytest.mark.django_db
def test_the_box_holds_the_exact_value_not_the_rounded_one(tenant_a, order, cbc, admin_a):
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "13.25", "Platelet count": "250000"}, actor=admin_a)
        result = LabResult.objects.get(order=order, parameter__name="Haemoglobin")
        assert result.entry_value == "13.25"
        assert LabResult.objects.get(order=order, parameter__name="Platelet count").entry_value == "250000"


@pytest.mark.django_db
def test_a_critical_call_can_be_recorded_before_release(client, tenant_a, order, cbc, admin_a):
    """The telephone call cannot wait for the paperwork."""
    client.force_login(admin_a)
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "6.1"}, actor=admin_a)
        result = LabResult.objects.get(order=order)
    url = reverse("lab:critical_call", args=(order.pk, result.pk))
    detail = reverse("lab:order_detail", kwargs={"pk": order.pk})
    assert url in client.get(detail).content.decode()
    client.post(url, {"told_to": "Dr Karim, by phone"})
    assert "Dr Karim, by phone" in client.get(detail).content.decode()


# ----------------------------------------------- seen through somebody else's role


@pytest.fixture
def signed_in_as(client, tenant_a):
    """A colleague holding one standard role and nothing more."""
    from django.contrib.auth import get_user_model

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


@pytest.mark.django_db
def test_a_doctor_sees_no_value_until_it_is_released(tenant_a, order, cbc, admin_a, signed_in_as):
    doctor = signed_in_as("Doctor")
    detail = reverse("lab:order_detail", kwargs={"pk": order.pk})
    report = reverse("lab:report", kwargs={"pk": order.pk})
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "6.1", "Platelet count": "251234"}, actor=admin_a)
        services.verify(order, actor=admin_a)
    page = doctor.get(detail)
    assert page.status_code == 200
    assert "251234" not in page.content.decode()
    assert "251234" not in doctor.get(report).content.decode()

    with tenant_context(tenant_a):
        services.release(order, actor=admin_a)
    assert "251234" in doctor.get(detail).content.decode()
    assert "251234" in doctor.get(report).content.decode()


@pytest.mark.django_db
def test_a_technician_cannot_sign_off_or_rewrite_a_report(tenant_a, order, cbc, admin_a, signed_in_as):
    bench = signed_in_as("Lab Technician")
    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "13", "Platelet count": "250000"}, actor=admin_a)
    assert bench.get(reverse("lab:order_detail", kwargs={"pk": order.pk})).status_code == 200
    assert bench.post(reverse("lab:verify_order", kwargs={"pk": order.pk})).status_code == 403
    with tenant_context(tenant_a):
        services.verify(order, actor=admin_a)
    assert bench.post(reverse("lab:release", kwargs={"pk": order.pk})).status_code == 403
    with tenant_context(tenant_a):
        services.release(order, actor=admin_a)
        result = LabResult.objects.get(order=order, parameter__name="Haemoglobin")
    amend = reverse("lab:amend_result", args=(order.pk, result.pk))
    assert bench.post(amend, {"value": "9", "reason": "typo"}).status_code == 403


@pytest.mark.django_db
def test_the_timeline_does_not_hint_at_an_unreleased_result(tenant_a, order, cbc, admin_a):
    from apps.lab.timeline_sources import _lab_orders

    with tenant_context(tenant_a):
        services.collect_sample(order, actor=admin_a)
        enter(order, cbc, {"Haemoglobin": "6.1", "Platelet count": "250000"}, actor=admin_a)
        services.verify(order, actor=admin_a)
        assert "critical" not in next(iter(_lab_orders(order.patient))).badge.lower()
        services.release(order, actor=admin_a)
        order.refresh_from_db()
        assert "critical" in next(iter(_lab_orders(order.patient))).badge.lower()
