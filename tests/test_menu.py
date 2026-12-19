"""The sidebar: every page somewhere, under a heading, and the open section the right one."""

import pytest

from apps.core.navigation import ICONS, MENU, MENU_GROUPS, build_menu, build_sidebar

pytestmark = pytest.mark.django_db


def test_every_section_has_a_place_and_an_icon():
    placed = [name for group in MENU_GROUPS for name in group["sections"]]
    sections = [section["label"] for section in MENU]
    assert sorted(placed) == sorted(sections), "a section missing here would land under More"
    assert len(placed) == len(set(placed)), "a section listed twice"
    assert set(sections) <= set(ICONS)


def test_nothing_is_lost_and_empty_headings_go(admin_a):
    everything = build_menu(admin_a)
    shown = [item for group in build_sidebar(everything) for item in group["items"]]
    assert [item["label"] for item in shown] == [s["label"] for s in everything] or sorted(
        item["label"] for item in shown
    ) == sorted(s["label"] for s in everything)

    # Somebody who may only see patients gets that heading and no empty ones.
    only = [section for section in everything if section["label"] in ("Dashboard", "Patients")]
    assert [group["title"] for group in build_sidebar(only)] == ["", "Patients"]


def test_a_section_nobody_placed_still_shows():
    stray = [{"label": "Something new", "children": [{"label": "Page", "key": "page", "href": "/x/"}]}]
    assert [group["title"] for group in build_sidebar(stray)] == ["More"]


def test_only_the_section_of_this_page_is_open(client, admin_a):
    client.force_login(admin_a)
    page = client.get("/patients/").content.decode()
    assert page.count('class="collapse nav-children show"') == 1
    opened = page.split('class="collapse nav-children show"', 1)[1].split("</div>", 1)[0]
    assert 'aria-current="page"' in opened and "All patients" in opened
    assert "bi-people" in page and "bootstrap-icons" in page


def test_dates_get_the_themed_calendar_on_every_page(client, admin_a):
    client.force_login(admin_a)
    page = client.get("/patients/").content.decode()
    assert "flatpickr@4.6.13/dist/flatpickr.min.js" in page and "flatpickr.min.css" in page


def test_every_page_in_the_menu_lights_its_own_entry(client, admin_a):
    """A page that lights another entry (All patients, on the page that registers one)
    leaves the reader unsure where they are. The waiting-hall board has no menu at all."""
    client.force_login(admin_a)
    wrong = []
    for section in build_menu(admin_a):
        for page in section["children"] or [section]:
            if page.get("key") == "board":
                continue
            response = client.get(page["href"])
            if response.status_code != 200:
                continue
            html = response.content.decode()
            current = html.split('aria-current="page"', 1)[0].rsplit("<a ", 1)[-1]
            if f'href="{page["href"]}"' not in current:
                wrong.append(page["href"])
    assert wrong == []


def test_the_menu_is_shown_in_the_readers_language(client, admin_a):
    admin_a.language = "bn"
    admin_a.save(update_fields=["language"])
    client.force_login(admin_a)
    page = client.get("/patients/").content.decode()
    assert "সব রোগী" in page and "ক্লিনিক্যাল" in page
    assert ">All patients<" not in page
    # The labels stay English underneath, because the headings are matched on them.
    assert build_sidebar(build_menu(admin_a))[1]["title"] == "Patients"
