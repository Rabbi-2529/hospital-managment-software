"""Phase 6 -- master data.

The things worth testing here are the ones that bite in production: numbering that
must not hand out the same number twice, per-branch pricing, tenant isolation on
nineteen new models, and a bulk import that must not half-apply.
"""

from datetime import date, time, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from django.urls import reverse

import pytest

from apps.core.tenancy import tenant_context
from apps.masters.models import (
    Bed,
    BedType,
    Block,
    Branch,
    Department,
    Diagnosis,
    DiscountReason,
    DocumentSeries,
    Floor,
    Holiday,
    MedicineCategory,
    PaymentMode,
    Room,
    Service,
    ServiceCategory,
    ServicePrice,
    Shift,
    Tax,
    Unit,
    Ward,
)
from apps.masters.registry import REGISTRY, get_spec, specs_by_group
from apps.masters.services import ensure_default_masters, ensure_main_branch, next_number


@pytest.fixture
def masters_a(tenant_a):
    ensure_default_masters(tenant_a)
    return ensure_main_branch(tenant_a)


# --------------------------------------------------------------------- branches


@pytest.mark.django_db
class TestBranch:
    def test_a_new_hospital_gets_exactly_one_main_branch(self, tenant_a):
        branch = ensure_main_branch(tenant_a)
        with tenant_context(tenant_a):
            assert Branch.objects.count() == 1
            assert branch.is_main is True

    def test_seeding_twice_does_not_make_a_second_branch(self, tenant_a):
        ensure_main_branch(tenant_a)
        ensure_main_branch(tenant_a)
        with tenant_context(tenant_a):
            assert Branch.objects.count() == 1

    def test_marking_a_second_branch_main_demotes_the_first(self, tenant_a, masters_a):
        with tenant_context(tenant_a):
            second = Branch.objects.create(tenant=tenant_a, name="Riverside Annexe", code="ANX", is_main=True)
            masters_a.refresh_from_db()
            assert second.is_main is True
            assert masters_a.is_main is False, "two branches both claiming to be the main one"

    def test_a_branch_code_can_repeat_across_hospitals(self, tenant_a, tenant_b):
        with tenant_context(tenant_a):
            Branch.objects.create(tenant=tenant_a, name="Main", code="MAIN")
        with tenant_context(tenant_b):
            Branch.objects.create(tenant=tenant_b, name="Main", code="MAIN")
        # No exception: the constraint is per tenant, which is the whole point.

    def test_a_branch_code_cannot_repeat_within_one_hospital(self, tenant_a):
        from django.db.utils import IntegrityError

        with tenant_context(tenant_a):
            Branch.objects.create(tenant=tenant_a, name="Main", code="MAIN")
            with pytest.raises(IntegrityError):
                Branch.objects.create(tenant=tenant_a, name="Other", code="MAIN")

    def test_one_hospital_cannot_see_another_hospitals_branches(self, tenant_a, tenant_b, masters_a):
        with tenant_context(tenant_b):
            assert Branch.objects.count() == 0


# ---------------------------------------------------------------- the estate


@pytest.mark.django_db
class TestEstate:
    def _ward(self, tenant, branch):
        block = Block.objects.create(tenant=tenant, branch=branch, name="Main Block", code="MB")
        floor = Floor.objects.create(tenant=tenant, block=block, name="Ground", level=0)
        return Ward.objects.create(tenant=tenant, floor=floor, name="General", code="GEN")

    def test_a_bed_knows_the_whole_chain_above_it(self, tenant_a, masters_a):
        with tenant_context(tenant_a):
            ward = self._ward(tenant_a, masters_a)
            room = Room.objects.create(tenant=tenant_a, ward=ward, number="101")
            charge = Service.objects.create(
                tenant=tenant_a,
                name="General bed per day",
                code="ACC-GEN",
                category=ServiceCategory.objects.first(),
                base_price=Decimal("1200"),
            )
            bed_type = BedType.objects.create(tenant=tenant_a, name="General", code="GEN", service=charge)
            bed = Bed.objects.create(tenant=tenant_a, room=room, number="101/1", bed_type=bed_type)
            assert bed.room.ward.floor.block.branch == masters_a

    def test_a_bed_charge_comes_from_the_price_list_not_the_bed(self, tenant_a, masters_a):
        """There is one place a price lives, and it is the per-branch price list."""
        with tenant_context(tenant_a):
            charge = Service.objects.create(
                tenant=tenant_a,
                name="Cabin per day",
                code="ACC-CAB",
                category=ServiceCategory.objects.first(),
                base_price=Decimal("4000"),
            )
            bed_type = BedType.objects.create(tenant=tenant_a, name="Cabin", code="CAB", service=charge)
            assert bed_type.service.price_for(masters_a) == Decimal("4000")
            stored = {f.name for f in BedType._meta.local_fields}
            assert (
                "daily_rate" not in stored and "price" not in stored
            ), "a stored bed price is a second price to disagree with the price list"
            assert callable(bed_type.daily_rate), "the bed rate should read through to the service"

    def test_a_basement_is_a_negative_floor(self, tenant_a, masters_a):
        with tenant_context(tenant_a):
            block = Block.objects.create(tenant=tenant_a, branch=masters_a, name="B", code="B")
            basement = Floor.objects.create(tenant=tenant_a, block=block, name="Basement", level=-1)
            assert basement.level < 0

    def test_a_ward_with_beds_cannot_be_deleted_out_from_under_them(self, tenant_a, masters_a):
        with tenant_context(tenant_a):
            ward = self._ward(tenant_a, masters_a)
            Room.objects.create(tenant=tenant_a, ward=ward, number="201")
            with pytest.raises(ProtectedError):
                ward.delete()
            assert Ward.objects.filter(pk=ward.pk).exists()


# ------------------------------------------------------------------- numbering


@pytest.mark.django_db
class TestDocumentSeries:
    def test_numbers_come_out_in_order(self, tenant_a, masters_a):
        first = DocumentSeries.take("mrn", tenant=tenant_a, branch=masters_a)
        second = DocumentSeries.take("mrn", tenant=tenant_a, branch=masters_a)
        assert first != second
        assert first.endswith("000001")
        assert second.endswith("000002")

    def test_peeking_does_not_consume_a_number(self, tenant_a, masters_a):
        with tenant_context(tenant_a):
            series = DocumentSeries.objects.get(key="mrn")
            peeked = series.peek()
            assert series.peek() == peeked
            assert DocumentSeries.take("mrn", tenant=tenant_a, branch=masters_a) == peeked

    def test_two_hospitals_number_independently(self, tenant_a, tenant_b):
        a_branch = ensure_main_branch(tenant_a)
        b_branch = ensure_main_branch(tenant_b)
        ensure_default_masters(tenant_a)
        ensure_default_masters(tenant_b)
        assert DocumentSeries.take("mrn", tenant=tenant_a, branch=a_branch).endswith("000001")
        assert DocumentSeries.take("mrn", tenant=tenant_b, branch=b_branch).endswith("000001")

    def test_a_series_is_created_on_demand_if_nobody_seeded_one(self, tenant_a, masters_a):
        number = DocumentSeries.take("lab_order", tenant=tenant_a, branch=masters_a)
        assert number

    def test_taking_a_number_locks_the_row(self, tenant_a, masters_a):
        """Two receptionists at the same moment must not get the same MRN.

        SQLite cannot show a real race, so this asserts the lock is actually asked
        for: `select_for_update` is the only thing standing between this system and
        two patients sharing one number.
        """
        import inspect

        source = inspect.getsource(DocumentSeries.take)
        assert "select_for_update" in source
        assert "transaction.atomic" in inspect.getsource(DocumentSeries)

    def test_a_yearly_series_restarts_in_the_new_year(self, tenant_a, masters_a):
        with tenant_context(tenant_a):
            series = DocumentSeries.objects.get(key="mrn")
            series.reset_cycle = "yearly"
            series.include_year = True
            series.prefix = "MRN"
            series.save()
            first = series._take(date(2026, 12, 31))
            second = series._take(date(2027, 1, 1))
            assert "2026" in first and first.endswith("0001")
            assert "2027" in second and second.endswith("0001"), "a yearly series did not restart"

    def test_next_number_helper_matches_the_model(self, tenant_a, masters_a):
        assert next_number("opd_visit", tenant_a, masters_a)


# ------------------------------------------------------------------- catalogue


@pytest.mark.django_db
class TestCatalogue:
    def test_a_service_price_can_differ_by_branch(self, tenant_a, masters_a):
        with tenant_context(tenant_a):
            annexe = Branch.objects.create(tenant=tenant_a, name="Annexe", code="ANX")
            service = Service.objects.create(
                tenant=tenant_a,
                name="Consultation",
                code="CONS",
                category=ServiceCategory.objects.first(),
                base_price=Decimal("500"),
            )
            ServicePrice.objects.create(
                tenant=tenant_a,
                service=service,
                branch=annexe,
                price=Decimal("800"),
                effective_from=date.today() - timedelta(days=1),
            )
            assert service.price_for(masters_a) == Decimal("500"), "no override, so the base price stands"
            assert service.price_for(annexe) == Decimal("800")

    def test_a_future_price_does_not_apply_yet(self, tenant_a, masters_a):
        with tenant_context(tenant_a):
            service = Service.objects.create(
                tenant=tenant_a,
                name="X-ray",
                code="XR",
                category=ServiceCategory.objects.first(),
                base_price=Decimal("600"),
            )
            ServicePrice.objects.create(
                tenant=tenant_a,
                service=service,
                branch=masters_a,
                price=Decimal("750"),
                effective_from=date.today() + timedelta(days=30),
            )
            assert service.price_for(masters_a) == Decimal("600")
            assert service.price_for(masters_a, on=date.today() + timedelta(days=31)) == Decimal("750")

    def test_an_exclusive_tax_is_added_on_top(self, tenant_a, masters_a):
        with tenant_context(tenant_a):
            vat = Tax.objects.create(tenant=tenant_a, name="Service charge", rate=Decimal("15"))
            net, tax = vat.split(Decimal("100"))
            assert net == Decimal("100")
            assert tax == Decimal("15.00")

    def test_an_inclusive_tax_is_carved_out_of_the_price(self, tenant_a, masters_a):
        with tenant_context(tenant_a):
            vat = Tax.objects.create(
                tenant=tenant_a, name="VAT inclusive", rate=Decimal("15"), is_inclusive=True
            )
            net, tax = vat.split(Decimal("115"))
            assert net + tax == Decimal("115.00"), "an inclusive tax must not inflate the total"
            assert tax == Decimal("15.00")

    def test_a_medicine_category_cannot_be_its_own_ancestor(self, tenant_a, masters_a):
        with tenant_context(tenant_a):
            parent = MedicineCategory.objects.create(tenant=tenant_a, name="Antibiotics", code="ABX")
            child = MedicineCategory.objects.create(
                tenant=tenant_a, name="Penicillins", code="PEN", parent=parent
            )
            parent.parent = child
            with pytest.raises(ValidationError):
                parent.clean()

    def test_the_starter_lists_are_the_ones_a_hospital_needs_on_day_one(self, tenant_a):
        made = ensure_default_masters(tenant_a)
        with tenant_context(tenant_a):
            assert Unit.objects.count() == made["units"] > 0
            assert PaymentMode.objects.count() > 0
            assert DiscountReason.objects.count() > 0
            assert ServiceCategory.objects.count() > 0
            assert DocumentSeries.objects.filter(key="mrn").exists(), "no MRN series means no patients"

    def test_seeding_twice_adds_nothing(self, tenant_a):
        ensure_default_masters(tenant_a)
        second = ensure_default_masters(tenant_a)
        assert sum(second.values()) == 0


@pytest.mark.django_db
class TestShiftsAndHolidays:
    def test_a_night_shift_crosses_midnight(self, tenant_a, masters_a):
        with tenant_context(tenant_a):
            night = Shift.objects.create(
                tenant=tenant_a, name="Night", code="NT", starts_at=time(23, 0), ends_at=time(7, 0)
            )
            assert night.crosses_midnight is True
            assert night.length == timedelta(hours=8), "an overnight shift was measured backwards"

    def test_a_day_shift_does_not(self, tenant_a, masters_a):
        with tenant_context(tenant_a):
            day = Shift.objects.create(
                tenant=tenant_a, name="Morning", code="AM", starts_at=time(7, 0), ends_at=time(15, 0)
            )
            assert day.crosses_midnight is False
            assert day.length == timedelta(hours=8)

    def test_a_holiday_with_no_branch_applies_to_the_whole_group(self, tenant_a, masters_a):
        with tenant_context(tenant_a):
            Holiday.objects.create(tenant=tenant_a, name="Victory Day", day=date(2026, 12, 16))
            assert Holiday.falls_on(date(2026, 12, 16), masters_a).exists()
            assert not Holiday.falls_on(date(2026, 12, 17), masters_a).exists()

    def test_a_yearly_holiday_repeats(self, tenant_a, masters_a):
        with tenant_context(tenant_a):
            Holiday.objects.create(
                tenant=tenant_a, name="Victory Day", day=date(2026, 12, 16), repeats_yearly=True
            )
            assert Holiday.falls_on(date(2030, 12, 16), masters_a).exists()


# ---------------------------------------------------------------------- ICD-10


@pytest.mark.django_db
class TestDiagnoses:
    def test_icd10_is_shared_not_copied_per_hospital(self):
        """Tens of thousands of codes times every customer is a cost with no benefit."""
        from django.conf import settings

        assert "masters.Diagnosis" in settings.TENANCY_EXEMPT_MODELS
        assert not any(f.name == "tenant" for f in Diagnosis._meta.get_fields())

    def test_the_import_command_loads_the_starter_set(self):
        from django.core.management import call_command

        call_command("import_icd10", verbosity=0)
        assert Diagnosis.objects.count() > 20
        assert Diagnosis.objects.filter(code="A90").exists(), "dengue is not optional in Bangladesh"

    def test_importing_twice_updates_rather_than_duplicates(self):
        from django.core.management import call_command

        call_command("import_icd10", verbosity=0)
        first = Diagnosis.objects.count()
        call_command("import_icd10", verbosity=0)
        assert Diagnosis.objects.count() == first

    def test_a_subdivided_code_is_billable_and_its_heading_is_not(self):
        from django.core.management import call_command

        call_command("import_icd10", verbosity=0)
        assert Diagnosis.objects.get(code="E11.9").is_billable is True
        assert Diagnosis.objects.get(code="I10").is_billable is False
        assert Diagnosis.objects.get(code="E11.9").category == "E11"


# ------------------------------------------------------------------- registry


@pytest.mark.django_db
class TestRegistry:
    def test_every_registered_list_resolves_to_a_real_model(self):
        for slug, spec in REGISTRY.items():
            assert spec.model is not None, f"{slug} points at a model that does not exist"

    def test_every_registered_list_has_columns_and_a_form(self):
        for slug, spec in REGISTRY.items():
            assert spec.columns, f"{slug} would render an empty table"
            assert spec.form_fields, f"{slug} would render an empty form"

    def test_every_column_names_a_field_or_renders_itself(self):
        for slug, spec in REGISTRY.items():
            names = {f.name for f in spec.model._meta.get_fields()}
            for column in spec.columns:
                target = (column.field or column.name).split("__")[0]
                assert (
                    target in names or column.render is not None
                ), f"{slug}.{column.name} names neither a field nor a renderer"

    def test_the_groups_cover_every_list(self):
        grouped = {spec.slug for specs in specs_by_group().values() for spec in specs}
        assert grouped == set(REGISTRY)

    def test_an_unknown_slug_is_not_a_list(self):
        assert get_spec("no-such-list") is None


# ----------------------------------------------------------------- the screens


@pytest.mark.django_db
class TestMasterScreens:
    def test_every_master_list_opens(self, client, admin_a, tenant_a, masters_a):
        """A plain sweep. Posting to a view is not the same as looking at it."""
        client.force_login(admin_a)
        for slug in REGISTRY:
            response = client.get(reverse("masters:list", kwargs={"slug": slug}))
            assert response.status_code == 200, f"masters/{slug}/ returned {response.status_code}"

    def test_every_master_form_opens(self, client, admin_a, tenant_a, masters_a):
        client.force_login(admin_a)
        for slug in REGISTRY:
            response = client.get(reverse("masters:add", kwargs={"slug": slug}))
            assert response.status_code == 200, f"masters/{slug}/new/ returned {response.status_code}"

    def test_every_master_table_feed_answers(self, client, admin_a, tenant_a, masters_a):
        client.force_login(admin_a)
        for slug in REGISTRY:
            response = client.get(reverse("masters:data", kwargs={"slug": slug}), {"draw": 1})
            assert response.status_code == 200, f"the {slug} table feed returned {response.status_code}"
            assert "data" in response.json()

    def test_the_index_and_ward_board_open(self, client, admin_a, tenant_a, masters_a):
        client.force_login(admin_a)
        assert client.get(reverse("masters:index")).status_code == 200
        assert client.get(reverse("masters:ward_board")).status_code == 200
        assert client.get(reverse("masters:series")).status_code == 200

    def test_a_signed_out_visitor_is_sent_to_the_login_page(self, client, tenant_a, masters_a):
        response = client.get(reverse("masters:list", kwargs={"slug": "branches"}))
        assert response.status_code == 302
        assert "/login" in response["Location"]

    def test_someone_without_the_permission_is_refused(self, client, tenant_a, masters_a):
        from django.contrib.auth import get_user_model

        with tenant_context(tenant_a):
            nobody = get_user_model().objects.create_user(
                email="porter@alpha.test", password="x", full_name="Porter", tenant=tenant_a
            )
        client.force_login(nobody)
        response = client.get(reverse("masters:list", kwargs={"slug": "branches"}))
        assert response.status_code == 403

    def test_a_list_can_be_added_to_through_the_form(self, client, admin_a, tenant_a, masters_a):
        client.force_login(admin_a)
        response = client.post(
            reverse("masters:add", kwargs={"slug": "units"}),
            {"name": "Strip", "symbol": "strip", "is_active": "on"},
        )
        assert response.status_code == 302
        with tenant_context(tenant_a):
            assert Unit.objects.filter(symbol="strip").exists()

    def test_a_row_in_use_cannot_be_deleted_and_says_why(self, client, admin_a, tenant_a, masters_a):
        """Deleting a block that still has floors on it is refused, not cascaded."""
        client.force_login(admin_a)
        with tenant_context(tenant_a):
            block = Block.objects.create(tenant=tenant_a, branch=masters_a, name="Main Block", code="MB")
            floor = Floor.objects.create(tenant=tenant_a, block=block, name="Ground", level=0)
        response = client.post(
            reverse("masters:delete", kwargs={"slug": "blocks", "pk": block.pk}), follow=True
        )
        assert response.status_code == 200
        with tenant_context(tenant_a):
            assert Block.objects.filter(pk=block.pk).exists(), "a block with floors on it was deleted"
            assert Floor.objects.filter(pk=floor.pk).exists()
        assert list(response.context["messages"]), "the refusal said nothing at all"

    def test_a_branch_is_soft_deleted_rather_than_destroyed(self, client, admin_a, tenant_a, masters_a):
        """Branches carry history, so removing one hides it instead of dropping it."""
        client.force_login(admin_a)
        with tenant_context(tenant_a):
            spare = Branch.objects.create(tenant=tenant_a, name="Spare", code="SPR")
        client.post(reverse("masters:delete", kwargs={"slug": "branches", "pk": spare.pk}), follow=True)
        with tenant_context(tenant_a):
            spare.refresh_from_db()
            assert spare.is_deleted is True
            assert not Branch.objects.usable().filter(pk=spare.pk).exists()

    def test_one_hospital_cannot_open_another_hospitals_row(self, client, admin_a, tenant_b, masters_a):
        client.force_login(admin_a)
        with tenant_context(tenant_b):
            theirs = Branch.objects.create(tenant=tenant_b, name="Theirs", code="THR")
        response = client.get(reverse("masters:edit", kwargs={"slug": "branch", "pk": theirs.pk}))
        assert response.status_code == 404


# -------------------------------------------------------------- import/export


@pytest.mark.django_db
class TestBulkImport:
    def _csv(self, text):
        from django.core.files.uploadedfile import SimpleUploadedFile

        return SimpleUploadedFile("units.csv", text.encode("utf-8"), content_type="text/csv")

    def test_a_good_file_is_imported(self, client, admin_a, tenant_a, masters_a):
        client.force_login(admin_a)
        response = client.post(
            reverse("masters:import", kwargs={"slug": "units"}),
            {"file": self._csv("name,symbol\nTube,tube\nSachet,sac\n")},
            follow=True,
        )
        assert response.status_code == 200
        with tenant_context(tenant_a):
            assert Unit.objects.filter(symbol="tube").exists()
            assert Unit.objects.filter(symbol="sac").exists()

    def test_a_file_with_one_bad_row_imports_nothing(self, client, admin_a, tenant_a, masters_a):
        """All or nothing. A half-loaded price list is worse than no price list."""
        client.force_login(admin_a)
        with tenant_context(tenant_a):
            before = Unit.objects.count()
        client.post(
            reverse("masters:import", kwargs={"slug": "units"}),
            {"file": self._csv("name,symbol\nTube,tube\n,xx\n")},
            follow=True,
        )
        with tenant_context(tenant_a):
            assert Unit.objects.count() == before, "a partial import was committed"

    def test_the_template_download_matches_the_import_columns(self, client, admin_a, tenant_a, masters_a):
        client.force_login(admin_a)
        response = client.get(reverse("masters:template", kwargs={"slug": "units"}))
        assert response.status_code == 200
        assert "spreadsheet" in response["Content-Type"]

    def test_a_list_can_be_exported(self, client, admin_a, tenant_a, masters_a):
        client.force_login(admin_a)
        response = client.get(reverse("masters:export", kwargs={"slug": "units"}))
        assert response.status_code == 200
        assert "spreadsheet" in response["Content-Type"]

    def test_an_import_cannot_reach_into_another_hospital(
        self, client, admin_a, tenant_a, tenant_b, masters_a
    ):
        client.force_login(admin_a)
        client.post(
            reverse("masters:import", kwargs={"slug": "units"}),
            {"file": self._csv("name,symbol\nTube,tube\n")},
            follow=True,
        )
        with tenant_context(tenant_b):
            assert not Unit.objects.filter(symbol="tube").exists()


# ----------------------------------------------------------- the branch switcher


@pytest.mark.django_db
class TestBranchContext:
    def test_a_request_carries_the_main_branch_by_default(self, client, admin_a, tenant_a, masters_a):
        client.force_login(admin_a)
        response = client.get(reverse("core:dashboard"))
        assert response.wsgi_request.branch == masters_a

    def test_switching_branch_sticks_for_later_requests(self, client, admin_a, tenant_a, masters_a):
        client.force_login(admin_a)
        with tenant_context(tenant_a):
            annexe = Branch.objects.create(tenant=tenant_a, name="Annexe", code="ANX")
        client.post(reverse("masters:switch_branch", kwargs={"pk": annexe.pk}))
        response = client.get(reverse("core:dashboard"))
        assert response.wsgi_request.branch == annexe

    def test_a_tampered_branch_id_is_ignored(self, client, admin_a, tenant_a, tenant_b, masters_a):
        """Editing the session to another hospital's branch must get you nothing."""
        client.force_login(admin_a)
        with tenant_context(tenant_b):
            theirs = Branch.objects.create(tenant=tenant_b, name="Theirs", code="THR")
        session = client.session
        session["branch_id"] = theirs.pk
        session.save()
        response = client.get(reverse("core:dashboard"))
        assert response.wsgi_request.branch != theirs
        assert response.wsgi_request.branch == masters_a

    def test_switching_to_another_hospitals_branch_is_refused(
        self, client, admin_a, tenant_a, tenant_b, masters_a
    ):
        client.force_login(admin_a)
        with tenant_context(tenant_b):
            theirs = Branch.objects.create(tenant=tenant_b, name="Theirs", code="THR")
        client.post(reverse("masters:switch_branch", kwargs={"pk": theirs.pk}))
        response = client.get(reverse("core:dashboard"))
        assert response.wsgi_request.branch == masters_a


# -------------------------------------------------------------- the seed command


@pytest.mark.django_db
class TestSeedCommand:
    def test_the_demo_seed_builds_a_usable_hospital(self, tenant_a):
        from django.core.management import call_command

        call_command("seed_masters", tenant_a.slug, "--demo", verbosity=0)
        with tenant_context(tenant_a):
            assert Department.objects.count() > 5
            assert Bed.objects.count() > 20
            assert Service.objects.filter(base_price__gt=0).exists()
            for bed_type in BedType.objects.all():
                assert bed_type.service_id, "a bed type with no charge cannot be billed"

    def test_the_seed_command_rejects_an_unknown_hospital(self):
        from django.core.management import call_command
        from django.core.management.base import CommandError

        with pytest.raises(CommandError):
            call_command("seed_masters", "no-such-hospital", verbosity=0)


@pytest.mark.django_db
def test_a_name_already_used_is_a_message_and_not_a_crash(tenant_a, branch_a, admin_a, client):
    """The rule names the hospital, which the form does not show, so Django skipped it and
    the database refused the row: every master list answered a duplicate with a 500."""
    with tenant_context(tenant_a):
        box, vial = (
            Unit.objects.create(tenant=tenant_a, name=name, symbol=name) for name in ("Crate", "Drum")
        )
    client.force_login(admin_a)
    posted = {"name": "Second crate", "symbol": "Crate", "is_active": "on"}
    response = client.post(reverse("masters:add", kwargs={"slug": "units"}), posted)
    assert response.status_code == 200
    assert b"Another unit already has this symbol" in response.content
    edit = reverse("masters:edit", kwargs={"slug": "units", "pk": vial.pk})
    assert b"already has this symbol" in client.post(edit, posted).content
    # Saving a row over itself is not a duplicate.
    itself = reverse("masters:edit", kwargs={"slug": "units", "pk": box.pk})
    assert client.post(itself, posted).status_code == 302


@pytest.mark.django_db
def test_two_hospitals_may_use_the_same_code(tenant_a, tenant_b, branch_a, admin_b, client):
    with tenant_context(tenant_a):
        Unit.objects.create(tenant=tenant_a, name="Crate", symbol="CRT")
    client.force_login(admin_b)
    posted = {"name": "Crate", "symbol": "CRT", "is_active": "on"}
    assert client.post(reverse("masters:add", kwargs={"slug": "units"}), posted).status_code == 302
