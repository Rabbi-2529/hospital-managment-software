"""English and বাংলা: who chooses, where it is kept, and whether every word has its Bangla."""

import re
from pathlib import Path

from django.conf import settings

import pytest
from babel.messages.pofile import read_po

from apps.branding.services import get_site_identity
from apps.core.tenancy import tenant_context

pytestmark = pytest.mark.django_db

PO = Path(settings.BASE_DIR) / "locale" / "bn" / "LC_MESSAGES" / "django.po"
TOKENS = re.compile(r"%\(\w+\)[sd]|%[sd]|_[A-Z]+_|\{\w*\}")


def lang_of(response):
    return re.search(r'<html lang="([^"]+)"', response.content.decode()).group(1)


def test_choosing_bangla_is_kept_on_the_person(client, admin_a):
    client.force_login(admin_a)
    response = client.post("/accounts/language/", {"language": "bn", "next": "/patients/"})
    assert response.status_code == 302 and response["Location"] == "/patients/"
    admin_a.refresh_from_db()
    assert admin_a.language == "bn"
    page = client.get("/patients/")
    assert lang_of(page) == "bn" and page["Content-Language"] == "bn"
    assert "রোগী নিবন্ধন করুন" in page.content.decode()


def test_back_to_english(client, admin_a):
    admin_a.language = "bn"
    admin_a.save(update_fields=["language"])
    client.force_login(admin_a)
    client.post("/accounts/language/", {"language": "en", "next": "/patients/"})
    assert lang_of(client.get("/patients/")) == "en"


def test_a_language_nobody_offers_falls_back_and_a_strange_address_is_not_followed(client, admin_a):
    client.force_login(admin_a)
    response = client.post("/accounts/language/", {"language": "xx", "next": "https://elsewhere.example/"})
    assert response["Location"] == "/"
    admin_a.refresh_from_db()
    assert admin_a.language == settings.LANGUAGE_CODE


def test_the_switch_takes_post_only(client):
    assert client.get("/accounts/language/").status_code == 405


def test_signed_out_the_choice_is_a_cookie_and_the_login_page_follows_it(client):
    response = client.post("/accounts/language/", {"language": "bn", "next": "/accounts/login/"})
    assert response.cookies[settings.LANGUAGE_COOKIE_NAME].value == "bn"
    page = client.get("/accounts/login/")
    assert lang_of(page) == "bn"
    assert "চালিয়ে যেতে সাইন ইন করুন" in page.content.decode()


def test_somebody_who_has_not_chosen_gets_the_hospitals_language(client, admin_a, tenant_a):
    with tenant_context(tenant_a):
        identity = get_site_identity(tenant_a)
        identity.default_language = "bn"
        identity.save()
    client.force_login(admin_a)
    assert lang_of(client.get("/patients/")) == "bn"
    # Their own choice wins over the hospital's.
    admin_a.language = "en"
    admin_a.save(update_fields=["language"])
    assert lang_of(client.get("/patients/")) == "en"


def test_both_languages_are_offered_in_their_own_names(client, admin_a):
    client.force_login(admin_a)
    page = client.get("/patients/").content.decode()
    assert ">English</button>" in page and ">বাংলা</button>" in page


def test_in_bangla_the_scripts_and_calendars_speak_bangla_too(client, admin_a):
    admin_a.language = "bn"
    admin_a.save(update_fields=["language"])
    client.force_login(admin_a)
    page = client.get("/patients/").content.decode()
    assert "window.HMS_TEXT" in page and '"Search...": "খুঁজুন..."' in page
    assert "flatpickr@4.6.13/dist/l10n/bn.js" in page
    assert "@fullcalendar/core@6.1.11/locales/bn.global.min.js" in page


def test_in_english_no_bangla_calendar_is_loaded(client, admin_a):
    client.force_login(admin_a)
    page = client.get("/patients/").content.decode()
    assert "l10n/bn.js" not in page


def test_every_word_has_its_bangla_with_the_same_blanks():
    """Run `manage.py translations extract` after adding words: this fails until they are translated."""
    with PO.open("rb") as fh:
        catalog = read_po(fh, locale="bn")
    missing, broken = [], []
    for message in catalog:
        if not message.id:
            continue
        english = message.id if isinstance(message.id, str) else message.id[0]
        bangla = message.string if isinstance(message.string, str) else message.string[0]
        if not bangla:
            missing.append(english)
        elif sorted(TOKENS.findall(english)) != sorted(TOKENS.findall(bangla)):
            broken.append(english)
    assert missing == [] and broken == []
