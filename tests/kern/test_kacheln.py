"""Seit 1.35.0: Titel und Beschreibung der Kacheln sind in der Verwaltung einstellbar."""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from infraportal.config import KNOWN_APPS, SYSTEMS_APP, load_settings
from infraportal.env import ConfigError
from infraportal.runtime_settings import DEFINITIONS

from ..conftest import base_env, csrf_from, login
from .test_settings_home import host_client


@pytest.fixture
def admin(tmp_path) -> Iterator[TestClient]:
    with host_client(base_env(tmp_path)) as client:
        login(client)
        yield client


def test_every_app_has_a_title_and_a_description_field_in_its_tab() -> None:
    by_key = {definition.key: definition for definition in DEFINITIONS}
    for app in KNOWN_APPS:
        for key in (app.title_key, app.description_key):
            definition = by_key[key]
            assert definition.app == app.id
            assert definition.default == ""
            assert definition.gui_only
            # Seit 3.19.0 gepflegt unter Anwendungen, nicht auf der Seite der Anwendung.
            assert definition.hidden
            assert definition.group == "Kachel auf der Startseite"
        assert f"Leer: „{app.title}“" in by_key[app.title_key].help


def test_empty_means_default_and_values_are_cleaned(tmp_path) -> None:
    default = load_settings(base_env(tmp_path))
    assert default.tiles == ()
    assert {app.id: app.title for app in default.apps} == {
        app.id: app.title for app in KNOWN_APPS if app.id in default.enabled_apps
    }
    own = load_settings(
        {
            **base_env(tmp_path),
            "TILE_TITLE_SYSTEMS": "  Server   und Systeme ",
            "TILE_DESCRIPTION_FIREWALL": "Freigaben",
        }
    )
    apps = {app.id: app for app in own.apps}
    assert apps[SYSTEMS_APP].title == "Server und Systeme"
    assert apps[SYSTEMS_APP].description == "Betriebssystem und installierte Software"
    assert apps["firewall"].title == "Firewall-Management"
    assert apps["firewall"].description == "Freigaben"
    # Pfad und Reihenfolge bleiben.
    assert [app.id for app in own.apps] == [app.id for app in default.apps]
    assert apps[SYSTEMS_APP].path == "/systems"


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("TILE_TITLE_SYSTEMS", "x" * 61, "höchstens 60 Zeichen"),
        ("TILE_DESCRIPTION_SYSTEMS", "x" * 121, "höchstens 120 Zeichen"),
    ],
)
def test_too_long_values_are_rejected(tmp_path, key: str, value: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_settings({**base_env(tmp_path), key: value})


def save_tile(client: TestClient, title: str, description: str = ""):
    """Titel und Beschreibung stehen seit 3.19.0 unter Verwaltung → Anwendungen."""
    token = csrf_from(client.get("/admin/apps").text)
    data = {
        "csrf_token": token,
        "enabled": [app.id for app in KNOWN_APPS],
        "title:systems": title,
        "description:systems": description,
    }
    return client.post("/admin/apps", data=data, follow_redirects=False)


def test_saved_tile_text_shows_on_the_home_page_and_in_the_bar(admin: TestClient) -> None:
    tab = admin.get(f"/admin/settings?app={SYSTEMS_APP}").text
    assert "Kachel auf der Startseite" not in tab
    assert 'id="TILE_TITLE_SYSTEMS"' not in tab
    apps = admin.get("/admin/apps").text
    assert 'name="title:systems" value="" maxlength="60" placeholder="Server / Systeme"' in apps
    assert 'name="description:firewall"' in apps
    saved = save_tile(admin, "Rechner", "Was läuft wo")
    assert saved.headers["location"] == "/admin/apps?msg=apps_saved"
    home = admin.get("/").text
    assert '<span class="tile-title">Rechner</span>' in home
    assert "Was läuft wo" in home
    assert "Betriebssystem und installierte Software" not in home
    assert 'name="title:systems" value="Rechner"' in admin.get("/admin/apps").text
    # Die Leiste oben nennt den neuen Titel; die Adresse bleibt.
    bar = admin.get("/systems/").text
    # Seit 3.16.0 im Aufklappmenü der Gruppe, mit Symbol vor dem Titel.
    assert re.search(r'<a href="/systems/" aria-current="page"><svg .*?</svg>Rechner</a>', bar)
    assert "Titel der Anwendungen" in admin.get("/admin/audit").text

    # Leer oder gleich der Vorgabe: Das Portal speichert nichts Eigenes.
    reset = save_tile(admin, "Server / Systeme", "")
    assert reset.status_code == 303
    again = admin.get("/").text
    assert '<span class="tile-title">Server / Systeme</span>' in again
    assert "Betriebssystem und installierte Software" in again
    assert 'name="title:systems" value=""' in admin.get("/admin/apps").text


def test_too_long_title_is_rejected_and_the_input_stays(admin: TestClient) -> None:
    response = save_tile(admin, "x" * 61)
    assert response.status_code == 400
    assert "höchstens 60 Zeichen" in response.text
    assert f'name="title:systems" value="{"x" * 61}"' in response.text
    long = save_tile(admin, "Rechner", "y" * 121)
    assert long.status_code == 400
    assert "höchstens 120 Zeichen" in long.text
    assert '<span class="tile-title">Server / Systeme</span>' in admin.get("/").text
