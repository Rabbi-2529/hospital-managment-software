"""Phase 2 -- the shared UI kit: DataTables, Select2 and the command palette.

These are built once and reused by every list screen in later phases, so a bug here
would be inherited by patients, lab orders, invoices and everything else.
"""

import json

from django.contrib.auth import get_user_model
from django.urls import reverse

import pytest

from apps.core.select2 import REGISTRY as SELECT2_REGISTRY
from apps.core.tenancy import tenant_context

User = get_user_model()
pytestmark = pytest.mark.django_db


@pytest.fixture
def staff_roster(tenant_a, tenant_b):
    """Eight staff in hospital A, three in hospital B."""
    for i in range(8):
        User.objects.create_user(
            email=f"a{i}@alpha.test",
            password="x-long-password-1",
            full_name=f"Alpha Staff {i:02d}",
            phone=f"0170000{i:04d}",
            tenant=tenant_a,
        )
    for i in range(3):
        User.objects.create_user(
            email=f"b{i}@beta.test",
            password="x-long-password-1",
            full_name=f"Beta Staff {i:02d}",
            tenant=tenant_b,
        )


class TestDataTable:
    def test_it_answers_in_the_shape_datatables_expects(self, client, admin_a, staff_roster):
        client.force_login(admin_a)
        response = client.get(reverse("accounts:user_table"), {"draw": "3", "start": "0", "length": "25"})
        assert response.status_code == 200
        payload = response.json()
        assert payload["draw"] == 3
        assert set(payload) == {"draw", "recordsTotal", "recordsFiltered", "data"}
        assert isinstance(payload["data"], list)

    def test_it_only_counts_this_hospitals_rows(self, client, admin_a, staff_roster):
        client.force_login(admin_a)
        payload = client.get(reverse("accounts:user_table")).json()
        assert payload["recordsTotal"] == 9  # 8 created + the administrator
        names = [row["full_name"] for row in payload["data"]]
        assert not any("Beta" in name for name in names)

    def test_searching_narrows_the_result(self, client, admin_a, staff_roster):
        client.force_login(admin_a)
        payload = client.get(reverse("accounts:user_table"), {"search[value]": "Staff 03"}).json()
        assert payload["recordsFiltered"] == 1
        assert payload["recordsTotal"] == 9
        assert payload["data"][0]["full_name"] == "Alpha Staff 03"

    def test_a_search_cannot_reach_another_hospital(self, client, admin_a, staff_roster):
        client.force_login(admin_a)
        payload = client.get(reverse("accounts:user_table"), {"search[value]": "Beta"}).json()
        assert payload["recordsFiltered"] == 0
        assert payload["data"] == []

    def test_paging_returns_one_page_at_a_time(self, client, admin_a, staff_roster):
        client.force_login(admin_a)
        payload = client.get(reverse("accounts:user_table"), {"start": "0", "length": "4"}).json()
        assert len(payload["data"]) == 4
        assert payload["recordsTotal"] == 9

        second = client.get(reverse("accounts:user_table"), {"start": "4", "length": "4"}).json()
        assert len(second["data"]) == 4
        assert second["data"][0]["full_name"] != payload["data"][0]["full_name"]

    def test_ordering_follows_the_requested_column(self, client, admin_a, staff_roster):
        client.force_login(admin_a)
        ascending = client.get(
            reverse("accounts:user_table"), {"order[0][column]": "0", "order[0][dir]": "asc", "length": "50"}
        ).json()
        descending = client.get(
            reverse("accounts:user_table"), {"order[0][column]": "0", "order[0][dir]": "desc", "length": "50"}
        ).json()
        assert ascending["data"][0]["full_name"] == descending["data"][-1]["full_name"]

    def test_a_silly_page_length_cannot_dump_the_table(self, client, admin_a, staff_roster):
        client.force_login(admin_a)
        payload = client.get(reverse("accounts:user_table"), {"length": "100000"}).json()
        assert len(payload["data"]) <= 200

    def test_broken_parameters_do_not_crash_it(self, client, admin_a, staff_roster):
        client.force_login(admin_a)
        response = client.get(
            reverse("accounts:user_table"),
            {"start": "abc", "length": "xyz", "order[0][column]": "99", "draw": "nonsense"},
        )
        assert response.status_code == 200

    def test_csv_export_covers_the_filtered_set(self, client, admin_a, staff_roster):
        client.force_login(admin_a)
        response = client.get(
            reverse("accounts:user_table"), {"export": "csv", "search[value]": "Alpha Staff"}
        )
        assert response.status_code == 200
        assert response["Content-Type"] == "text/csv"
        body = response.content.decode()
        assert "Alpha Staff 00" in body
        assert "Beta" not in body

    def test_export_strips_the_action_buttons(self, client, admin_a, staff_roster):
        client.force_login(admin_a)
        body = client.get(reverse("accounts:user_table"), {"export": "csv"}).content.decode()
        assert "<a" not in body
        assert "btn" not in body

    def test_it_needs_the_view_permission(self, client, user_a):
        client.force_login(user_a)
        assert client.get(reverse("accounts:user_table")).status_code == 403

    def test_it_needs_a_hospital(self, client, platform_user):
        client.force_login(platform_user)
        assert client.get(reverse("accounts:user_table")).status_code == 403


class TestSelect2:
    def test_every_registered_source_is_usable(self):
        """A typo in a registration would only surface at runtime otherwise."""
        assert "user" in SELECT2_REGISTRY
        assert "role" in SELECT2_REGISTRY
        for key, source in SELECT2_REGISTRY.items():
            assert source.search_fields, f"{key} has no searchable fields"
            assert callable(source.label)

    def test_it_returns_the_select2_payload(self, client, admin_a, staff_roster):
        client.force_login(admin_a)
        response = client.get(reverse("core:select2", args=["user"]), {"q": "Alpha Staff"})
        assert response.status_code == 200
        payload = response.json()
        assert "results" in payload and "pagination" in payload
        assert payload["results"][0]["text"].startswith("Alpha Staff")
        assert "subtitle" in payload["results"][0]

    def test_results_stop_at_the_hospital_boundary(self, client, admin_a, staff_roster):
        client.force_login(admin_a)
        payload = client.get(reverse("core:select2", args=["user"]), {"q": "Beta"}).json()
        assert payload["results"] == []

    def test_pagination_reports_whether_more_exist(self, client, admin_a, tenant_a):
        with tenant_context(tenant_a):
            for i in range(25):
                User.objects.create_user(
                    email=f"many{i}@alpha.test",
                    password="x-long-password-1",
                    full_name=f"Many Staff {i:02d}",
                    tenant=tenant_a,
                )
        client.force_login(admin_a)
        first = client.get(reverse("core:select2", args=["user"]), {"q": "Many"}).json()
        assert first["pagination"]["more"] is True
        assert len(first["results"]) == 20

        second = client.get(reverse("core:select2", args=["user"]), {"q": "Many", "page": "2"}).json()
        assert second["pagination"]["more"] is False
        assert len(second["results"]) == 5

    def test_an_unknown_source_is_a_404(self, client, admin_a):
        client.force_login(admin_a)
        assert client.get(reverse("core:select2", args=["patients-secret"])).status_code == 404

    def test_it_refuses_without_the_matching_permission(self, client, user_a):
        client.force_login(user_a)
        assert client.get(reverse("core:select2", args=["user"])).status_code == 403

    def test_it_refuses_anonymous_visitors(self, client, db):
        assert client.get(reverse("core:select2", args=["user"])).status_code == 403


class TestCommandPalette:
    def test_a_short_term_returns_nothing(self, client, admin_a, staff_roster):
        client.force_login(admin_a)
        payload = client.get(reverse("core:omnisearch"), {"q": "a"}).json()
        assert payload["groups"] == []

    def test_it_finds_staff(self, client, admin_a, staff_roster):
        client.force_login(admin_a)
        payload = client.get(reverse("core:omnisearch"), {"q": "Alpha Staff"}).json()
        assert payload["groups"]
        group = payload["groups"][0]
        assert group["key"] == "staff"
        assert group["items"][0]["url"].startswith("/accounts/staff/")

    def test_it_cannot_see_another_hospital(self, client, admin_a, staff_roster):
        client.force_login(admin_a)
        payload = client.get(reverse("core:omnisearch"), {"q": "Beta Staff"}).json()
        assert payload["groups"] == []

    def test_providers_the_user_cannot_use_are_hidden(self, client, user_a, staff_roster):
        client.force_login(user_a)  # no permissions
        payload = client.get(reverse("core:omnisearch"), {"q": "Alpha Staff"}).json()
        assert payload["groups"] == []

    def test_it_refuses_anonymous_visitors(self, client, db):
        assert client.get(reverse("core:omnisearch"), {"q": "anything"}).status_code == 403


class TestThemeTokenEndpoint:
    def test_it_returns_the_live_tokens(self, client, admin_a):
        client.force_login(admin_a)
        response = client.get(reverse("branding:theme_tokens"))
        assert response.status_code == 200
        payload = json.loads(response.content)
        assert payload["tokens"]["primary"].startswith("#")
        assert payload["mode"] in {"light", "dark", "system"}

    def test_it_refuses_anonymous_visitors(self, client, db):
        assert client.get(reverse("branding:theme_tokens")).status_code == 403


class TestWhatATableCellSays:
    """Every list sent datetimes out as raw UTC, to the screen and to the CSV."""

    def test_a_late_night_time_is_shown_on_the_local_day(self):
        from datetime import UTC, datetime

        from apps.core.datatables import exported, shown

        # 20:30 UTC on the 16th is 02:30 on the 17th in Dhaka.
        late = datetime(2026, 12, 16, 20, 30, tzinfo=UTC)
        assert shown(late) == "17 Dec 2026, 02:30"
        assert exported(late) == "2026-12-17 02:30"

    def test_a_plain_date_keeps_its_day(self):
        from datetime import date

        from apps.core.datatables import exported, shown

        assert shown(date(2026, 1, 5)) == "5 Jan 2026"
        assert exported(date(2026, 1, 5)) == "2026-01-05"

    def test_a_badge_exports_its_words(self):
        from apps.core.datatables import exported, shown

        badge = {"label": "Reported", "css": "badge-success"}
        assert shown(badge) == badge
        assert exported(badge) == "Reported"

    def test_no_code_formats_a_stored_time_without_making_it_local(self):
        """`f"{x.seen_at:%d %b}"` prints UTC: yesterday's date until six in the morning."""
        import re
        from pathlib import Path

        from django.conf import settings

        raw = re.compile(r"\{[\w.]+_at:%|\w+\.\w+_at\.strftime\(")
        found = [
            f"{path.name}: {line.strip()}"
            for path in (Path(settings.BASE_DIR) / "apps").rglob("*.py")
            for line in path.read_text(encoding="utf-8").splitlines()
            # Clock times on a rota have no zone to convert from.
            if raw.search(line) and "shift." not in line and "self.starts_at" not in line
        ]
        assert found == []

    def test_what_somebody_typed_never_reaches_a_list_as_html(self):
        """A name with a tag in it ran as a script in an administrator's browser."""
        from django.utils.html import format_html
        from django.utils.translation import gettext_lazy

        from apps.core.datatables import shown

        typed = '<img src=x onerror="alert(1)">'
        assert "<" not in shown(typed)
        assert "<" not in shown({"label": typed, "css": "x"})["label"]
        assert "<" not in shown([typed])[0]
        assert "<" not in shown(gettext_lazy("<b>x</b>"))
        assert shown(format_html("<b>{}</b>", "<i>")) == "<b>&lt;i&gt;</b>"
        assert shown(3) == 3 and shown(True) is True and shown(None) is None

    def test_the_patient_list_escapes_a_name(self, client, admin_a, tenant_a, branch_a):
        from django.urls import reverse

        from apps.patients.services import register_patient

        register_patient(
            tenant=tenant_a, branch=branch_a, full_name="Mina <script>x</script>", gender="female"
        )
        client.force_login(admin_a)
        body = client.get(reverse("patients:data"), {"draw": 1, "length": 10}).content.decode()
        assert "Mina &lt;script&gt;" in body
        assert "<script>" not in body
