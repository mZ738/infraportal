"""Anwendungen ein- und ausschalten, Reihenfolge (seit 1.40.0).

Alle Anwendungen sind immer installiert, in der Verwaltung ein- und ausschaltbar, und ihre
Reihenfolge im Portal ist änderbar. ENABLED_APPS aus portal.env übernimmt das Portal
einmalig, danach zählt nur noch die Auswahl in der Verwaltung.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import KNOWN_APPS, group_apps, load_settings
from infraportal.db import Database
from infraportal.env import ConfigError
from infraportal.host import PortalHost
from infraportal.repository import ROLE_USER, Repository
from infraportal.runtime_settings import (
    APPS_IMPORTED_KEY,
    SettingsStore,
    resolve_settings,
)

from ..conftest import base_env, csrf_from, login

ALL = tuple(app.id for app in KNOWN_APPS)
OTHER = "ein-zweites-langes-passwort"


def host_client(env: dict[str, str]) -> TestClient:
    return TestClient(
        PortalHost(env, start_scheduler=False), base_url="https://portal.example.test"
    )


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return base_env(tmp_path)


@pytest.fixture
def admin(env: dict[str, str]) -> Iterator[TestClient]:
    with host_client(env) as client:
        login(client)
        yield client


def store(env: dict[str, str]) -> SettingsStore:
    return SettingsStore(Database(Path(env["DATABASE_PATH"])))


def post_apps(client: TestClient, enabled: tuple[str, ...], move: str = ""):
    token = csrf_from(client.get("/admin/apps").text)
    data: dict[str, object] = {"csrf_token": token, "enabled": list(enabled)}
    if move:
        data["move"] = move
    return client.post("/admin/apps", data=data, follow_redirects=False)


def nav_order(html: str) -> list[str]:
    main = html.split("<main", 1)[1]
    found = []
    for app_id in ALL:
        # Nur die Kacheln zählen: Die Bausteine der Startseite (seit 4.10.0) verlinken auch.
        position = main.find(f'<a class="tile" href="/{app_id}/"')
        if position >= 0:
            found.append((position, app_id))
    return [app_id for _, app_id in sorted(found)]


# --- Einstellungen ---------------------------------------------------------------------


def test_all_apps_by_default_in_the_shipped_order(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path))
    assert settings.enabled_apps == ALL
    assert settings.app_order == ALL


def test_disabled_and_order_from_the_portal(tmp_path: Path) -> None:
    settings = load_settings(
        {
            **base_env(tmp_path),
            "APPS_DISABLED": "firewall,gibtsnichtmehr",
            "APPS_ORDER": "software,systems",
        }
    )
    assert settings.app_order[:2] == ("software", "systems")
    assert set(settings.app_order) == set(ALL)
    assert "firewall" not in settings.enabled_apps
    assert [app.id for app in settings.apps] == list(settings.enabled_apps)
    assert settings.enabled_apps[0] == "software"
    assert [app.id for app in settings.all_apps] == list(settings.app_order)


def test_at_least_one_app_stays_enabled(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="mindestens eine"):
        load_settings({**base_env(tmp_path), "APPS_DISABLED": ",".join(ALL)})


# --- Einmalige Übernahme aus portal.env ------------------------------------------------


def test_enabled_apps_is_imported_once(env: dict[str, str]) -> None:
    settings, problem = resolve_settings({**env, "ENABLED_APPS": "firewall,certmanager"})
    assert problem is None
    assert settings.enabled_apps == ("certmanager", "firewall")
    stored = store(env).values()
    assert stored["APPS_DISABLED"] == (
        "adperm,systems,software,monitoring,vulnerabilities,sap,tickets,adcompare,ticketboard,"
        "adwatch,reports,automic,licenses,tasks,docs,git,sappackages"
    )
    assert store(env).meta(APPS_IMPORTED_KEY)
    # Danach zählt nur noch das Portal; ein geänderter Wert in portal.env bleibt ohne Wirkung.
    again, _ = resolve_settings({**env, "ENABLED_APPS": "systems"})
    assert again.enabled_apps == ("certmanager", "firewall")


def test_without_enabled_apps_everything_stays_on(env: dict[str, str]) -> None:
    settings, _ = resolve_settings(env)
    assert settings.enabled_apps == ALL
    assert "APPS_DISABLED" not in store(env).values()
    assert store(env).meta(APPS_IMPORTED_KEY)


# --- Verwaltung → Anwendungen ----------------------------------------------------------


def test_page_lists_all_apps(admin: TestClient) -> None:
    page = admin.get("/admin/apps")
    assert page.status_code == 200
    assert 'href="/admin/apps" aria-current="page"' in page.text
    for app in KNOWN_APPS:
        assert f'name="enabled" value="{app.id}" checked' in page.text


def test_switch_off_takes_effect_without_restart(admin: TestClient) -> None:
    done = post_apps(admin, tuple(a for a in ALL if a != "firewall"))
    assert done.status_code == 303
    assert done.headers["location"] == "/admin/apps?msg=apps_saved"
    assert "Die Auswahl der Anwendungen gilt ab sofort." in admin.get(done.headers["location"]).text
    assert admin.get("/firewall/", follow_redirects=False).status_code == 404
    assert 'href="/firewall/"' not in admin.get("/").text.split("<main", 1)[1]
    # Wieder einschalten: Die Daten waren nie weg.
    post_apps(admin, ALL)
    assert admin.get("/firewall/", follow_redirects=False).status_code != 404
    log = admin.get("/admin/audit").text
    assert "Anwendungen ein-/ausschalten" in log


def grouped(order: Sequence[str]) -> list[str]:
    """Seit 3.16.0 stehen die Kacheln nach Gruppe; innerhalb gilt die eingestellte Reihenfolge."""
    known = {app.id: app for app in KNOWN_APPS}
    return [app.id for group in group_apps(known[app_id] for app_id in order) for app in group.apps]


def test_move_changes_the_order_on_the_home_page(admin: TestClient) -> None:
    assert nav_order(admin.get("/").text) == grouped(ALL)
    # Zwei Anwendungen derselben Gruppe tauschen, damit man es auf der Startseite sieht.
    index = ALL.index("software")
    assert ALL[index - 1] == "systems"
    done = post_apps(admin, ALL, move="up:software")
    assert done.status_code == 303
    expected = [*ALL[: index - 1], "software", "systems", *ALL[index + 1 :]]
    assert nav_order(admin.get("/").text) == grouped(expected) != grouped(ALL)
    assert store_order(admin) == ",".join(expected)
    # Zurück an die mitgelieferte Stelle: Die Reihenfolge wird nicht mehr gespeichert.
    post_apps(admin, ALL, move="down:software")
    assert nav_order(admin.get("/").text) == grouped(ALL)
    assert "Reihenfolge der Anwendungen" in admin.get("/admin/audit").text


def store_order(client: TestClient) -> str:
    host = client.app
    assert isinstance(host, PortalHost)
    return SettingsStore(Database(Path(host.env["DATABASE_PATH"]))).values()["APPS_ORDER"]


def test_cannot_switch_off_everything(admin: TestClient) -> None:
    refused = post_apps(admin, ())
    assert refused.status_code == 400
    assert "Mindestens eine Anwendung muss eingeschaltet bleiben." in refused.text
    assert "<title>Fehler:" in refused.text
    assert admin.get("/firewall/", follow_redirects=False).status_code != 404


def test_unknown_move_is_rejected(admin: TestClient) -> None:
    assert post_apps(admin, ALL, move="up:gibtsnicht").status_code == 400


def test_only_admins(env: dict[str, str]) -> None:
    with host_client(env) as client:
        login(client)  # legt die Datenbank und den Admin an
        Repository(Database(Path(env["DATABASE_PATH"]))).create_user(
            "nutzer", OTHER, ROLE_USER, apps=list(ALL)
        )
        client.post("/logout", data={"csrf_token": csrf_from(client.get("/account").text)})
        login(client, "nutzer", OTHER)
        assert client.get("/admin/apps", follow_redirects=False).status_code in (303, 403)
        token = csrf_from(client.get("/account").text)
        response = client.post(
            "/admin/apps",
            data={"csrf_token": token, "enabled": ["firewall"]},
            follow_redirects=False,
        )
        assert response.status_code in (303, 403)
        assert client.get("/certmanager/", follow_redirects=False).status_code != 404


def test_csrf_is_checked(admin: TestClient) -> None:
    response = admin.post("/admin/apps", data={"csrf_token": "x", "enabled": ["firewall"]})
    assert response.status_code == 403
