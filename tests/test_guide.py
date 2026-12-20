"""The in-app guide: it opens for everybody, and never links to a page the reader cannot open."""

from django.contrib.auth import get_user_model
from django.urls import reverse

import pytest

from apps.core.guide import GUIDE
from apps.core.navigation import MENU

pytestmark = pytest.mark.django_db


def menu_keys():
    keys = set()
    for section in MENU:
        keys.add(section.get("key"))
        keys.update(child.get("key") for child in section.get("children", []))
    return keys - {None}


def test_every_step_points_at_a_real_menu_entry():
    known = menu_keys()
    for chapter in GUIDE:
        for _text, key in chapter["steps"]:
            assert key is None or key in known, f"{chapter['id']}: no menu entry '{key}'"


def test_chapters_have_unique_anchors():
    ids = [chapter["id"] for chapter in GUIDE]
    assert len(ids) == len(set(ids))


def test_the_administrator_gets_the_guide_with_links(client, admin_a, branch_a):
    client.force_login(admin_a)
    response = client.get(reverse("core:guide"))
    assert response.status_code == 200
    page = response.content.decode()
    assert "Set up your hospital (once)" in page
    assert f'href="{reverse("accounts:user_list")}"' in page
    assert f'href="{reverse("core:guide")}"' in page  # in the menu


def test_someone_with_no_role_reads_it_but_gets_no_links_they_cannot_use(client, tenant_a, branch_a):
    nobody = get_user_model().objects.create_user(email="new@alpha.test", full_name="New", tenant=tenant_a)
    client.force_login(nobody)
    page = client.get(reverse("core:guide")).content.decode()
    assert "Staff, roles and who can do what" in page
    assert f'href="{reverse("accounts:user_list")}"' not in page
    assert f'href="{reverse("audit:list")}"' not in page


def test_it_is_in_bangla_for_a_bangla_reader(client, admin_a, branch_a):
    admin_a.language = "bn"
    admin_a.save(update_fields=["language"])
    client.force_login(admin_a)
    page = client.get(reverse("core:guide")).content.decode()
    assert "Set up your hospital (once)" not in page
    assert "আপনার হাসপাতাল সাজান (একবারই)" in page
