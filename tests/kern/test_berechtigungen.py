"""Seit 3.18.0: Verwaltung → Berechtigungen, die Rollen vieler Benutzer auf einer Seite.

Mehrere Benutzer lassen sich gleichzeitig je Anwendung berechtigen. Dazu die angeglichenen Seiten:
Vorschlagslisten mit Seitenleiste, Menü „Mehr“ mit Symbolen, Benutzer nach Gruppen.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import KNOWN_APPS
from infraportal.db import Database
from infraportal.repository import ROLE_ADMIN, ROLE_USER, ROLE_VIEWER, Repository
from infraportal.role_info import ROLE_INFO

from ..conftest import base_env, csrf_from, login
from .test_app_auswahl import OTHER, host_client

APPS = [app.id for app in KNOWN_APPS]


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return base_env(tmp_path)


@pytest.fixture
def repository(env: dict[str, str]) -> Repository:
    return Repository(Database(Path(env["DATABASE_PATH"])))


@pytest.fixture
def admin(env: dict[str, str], repository: Repository) -> Iterator[TestClient]:
    with host_client(env) as client:
        login(client)
        for name in ("anna", "bernd", "carla"):
            repository.create_user(name, OTHER, ROLE_USER, apps=[])
        repository.create_user("chef", OTHER, ROLE_ADMIN)
        yield client


def roles(repository: Repository, name: str) -> dict[str, str]:
    row = next(row for row in repository.user_rows() if row.username == name)
    return {app: row.role_for(app) for app in APPS if row.role_for(app) != "none"}


def form(client: TestClient, path: str = "/admin/permissions") -> dict[str, str]:
    """Das Formular so, wie der Browser es unverändert absenden würde."""
    import re

    page = client.get(path).text
    data = {"csrf_token": csrf_from(page)}
    for name, value in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page):
        data.setdefault(name, value)
    for name, body in re.findall(r'<select name="([^"]+)"[^>]*>(.*?)</select>', page, re.S):
        chosen = re.search(r'<option value="([^"]*)" selected>', body)
        data[name] = (
            chosen.group(1) if chosen else re.search(r'<option value="([^"]*)"', body).group(1)
        )
    return data


def index_of(data: dict[str, str], name: str) -> str:
    return next(
        key.split(":")[1]
        for key, value in data.items()
        if key.startswith("user:") and value == name
    )


def test_the_table_lists_users_and_apps_by_group(admin: TestClient) -> None:
    page = admin.get("/admin/permissions").text
    assert "<h2>Berechtigungen</h2>" in page
    assert page.count('class="perm-group"') == 5  # seit 3.52.0 mit „Dokumentation“
    assert page.count('class="perm-app tone-') == len(APPS)
    assert "Admin: alle Anwendungen" in page
    data = form(admin)
    assert sorted(value for key, value in data.items() if key.startswith("user:")) == [
        "anna",
        "bernd",
        "carla",
    ]
    assert sum(key.startswith("role:") for key in data) == 3 * len(APPS)
    assert sum(key.startswith("all:") for key in data) == len(APPS)
    assert 'aria-current="page"><svg' in page
    assert ">Berechtigungen</a>" in page


def test_one_group_at_a_time(admin: TestClient, repository: Repository) -> None:
    """Seit 3.33.0: Reiter je Gruppe; gezeigt und gespeichert werden nur deren Anwendungen."""
    page = admin.get("/admin/permissions").text
    assert page.count('class="tabs perm-tabs"') == 1
    assert '<a href="/admin/permissions" aria-current="page">Alle</a>' in page
    assert '<a href="/admin/permissions?group=Inventar">Inventar</a>' in page

    inventory = [app.id for app in KNOWN_APPS if app.group == "Inventar"]
    page = admin.get("/admin/permissions?group=inventar").text
    assert page.count('class="perm-group"') == 1
    assert page.count('class="perm-app tone-') == len(inventory)
    assert '<a href="/admin/permissions?group=Inventar" aria-current="page">Inventar</a>' in page
    assert f'colspan="{len(inventory)}" class="muted perm-first">Admin: alle Anwendungen' in page

    data = form(admin, "/admin/permissions?group=Inventar")
    assert data["group"] == "Inventar"
    assert sum(key.startswith("role:") for key in data) == 3 * len(inventory)
    other = next(app for app in APPS if app not in inventory)
    repository.set_app_role("anna", other, ROLE_USER)
    data[f"all:{inventory[0]}"] = ROLE_VIEWER
    answer = admin.post("/admin/permissions", data=data, follow_redirects=False)
    assert answer.headers["location"] == "/admin/permissions?group=Inventar&msg=permissions_saved"
    # Die nicht gezeigte Anwendung bleibt, wie sie war.
    assert roles(repository, "anna") == {inventory[0]: ROLE_VIEWER, other: ROLE_USER}

    # Eine unbekannte Gruppe zeigt alle Anwendungen.
    assert admin.get("/admin/permissions?group=gibt-es-nicht").text.count("perm-app tone-") == len(
        APPS
    )


def test_every_app_explains_its_roles(admin: TestClient) -> None:
    """Seit 3.32.0: das „i“ je Spalte; eine neue Anwendung ohne Text macht den Test rot."""
    assert set(ROLE_INFO) == {app.id for app in KNOWN_APPS}
    page = admin.get("/admin/permissions").text
    for app in APPS:
        assert page.count(f'popovertarget="perm-info-{app}"') == 2  # „i“ und „Schließen“
        assert f'<div id="perm-info-{app}" popover' in page
    assert page.count("<dt>Nur-Lesen</dt>") == len(APPS)
    # AD-Vergleich und Berichte lesen nur: kein Absatz „Benutzer“.
    assert page.count("<dt>Benutzer</dt>") == len(APPS) - 2
    assert "Wie Nur-Lesen, dazu: Aufträge senden" in page
    assert "Produkt anlegen und den Ordner eines Produkts festlegen" in page


def test_many_cells_are_saved_at_once(admin: TestClient, repository: Repository) -> None:
    data = form(admin)
    data[f"role:{index_of(data, 'anna')}:tickets"] = ROLE_USER
    data[f"role:{index_of(data, 'anna')}:sap"] = ROLE_VIEWER
    data[f"role:{index_of(data, 'carla')}:firewall"] = ROLE_USER
    answer = admin.post("/admin/permissions", data=data, follow_redirects=False)
    assert answer.headers["location"] == "/admin/permissions?msg=permissions_saved"
    assert roles(repository, "anna") == {"sap": ROLE_VIEWER, "tickets": ROLE_USER}
    assert roles(repository, "bernd") == {}
    assert roles(repository, "carla") == {"firewall": ROLE_USER}
    audit = admin.get("/admin/audit").text
    assert "anna: sap=viewer, tickets=user" in audit
    assert "carla: firewall=user" in audit
    # Unverändert abgesendet: nichts passiert.
    again = admin.post("/admin/permissions", data=form(admin), follow_redirects=False)
    assert again.headers["location"] == "/admin/permissions?msg=permissions_unchanged"
    assert "Es wurde nichts geändert." in admin.get(again.headers["location"]).text


def test_one_app_for_all_shown_users(admin: TestClient, repository: Repository) -> None:
    repository.set_app_role("bernd", "tickets", ROLE_VIEWER)
    data = form(admin)
    data["all:tickets"] = ROLE_USER
    assert admin.post("/admin/permissions", data=data, follow_redirects=False).status_code == 303
    for name in ("anna", "bernd", "carla"):
        assert roles(repository, name) == {"tickets": ROLE_USER}, name
    # Nur die gezeigten: Mit Suche trifft „alle“ nur die Treffer.
    data = form(admin, "/admin/permissions?q=ann")
    assert [value for key, value in data.items() if key.startswith("user:")] == ["anna"]
    data["all:tickets"] = "none"
    answer = admin.post("/admin/permissions", data=data, follow_redirects=False)
    assert answer.headers["location"] == "/admin/permissions?q=ann&msg=permissions_saved"
    assert roles(repository, "anna") == {}
    assert roles(repository, "bernd") == {"tickets": ROLE_USER}


def test_admins_and_unknown_values_are_left_alone(
    admin: TestClient, repository: Repository
) -> None:
    data = form(admin)
    # Ein untergeschobener Admin wird übersprungen, ein unbekannter Name auch.
    data["user:40"] = "chef"
    data["role:40:tickets"] = ROLE_VIEWER
    data["user:41"] = "gibt-es-nicht"
    data["role:41:tickets"] = ROLE_VIEWER
    answer = admin.post("/admin/permissions", data=data, follow_redirects=False)
    assert answer.headers["location"] == "/admin/permissions?msg=permissions_unchanged"
    data = form(admin)
    data[f"user:{len([k for k in data if k.startswith('user:')])}"] = "chef"
    assert admin.post("/admin/permissions", data=data, follow_redirects=False).status_code == 303
    assert next(r for r in repository.user_rows() if r.username == "chef").role == ROLE_ADMIN
    bad = form(admin)
    bad[f"role:{index_of(bad, 'anna')}:tickets"] = "admin"
    assert admin.post("/admin/permissions", data=bad).status_code == 400
    bad = form(admin)
    bad["all:tickets"] = "alles"
    assert admin.post("/admin/permissions", data=bad).status_code == 400
    assert roles(repository, "anna") == {}


def test_only_admins_and_only_with_token(env: dict[str, str], repository: Repository) -> None:
    with host_client(env) as client:
        login(client)
        repository.create_user("anna", OTHER, ROLE_USER, apps=["tickets"])
        data = form(client)
        assert (
            client.post("/admin/permissions", data={**data, "csrf_token": "x"}).status_code == 403
        )
        client.post("/logout", data={"csrf_token": data["csrf_token"]})
        assert login(client, "anna", OTHER).status_code == 303
        assert client.get("/admin/permissions").status_code == 403
        assert client.post("/admin/permissions", data=data).status_code == 403
    assert roles(repository, "anna") == {"tickets": ROLE_USER}


# --- Angeglichene Seiten --------------------------------------------------------------------------


def test_suggestions_have_a_side_navigation(admin: TestClient) -> None:
    page = admin.get("/suggestions").text
    assert '<nav class="side-nav" aria-label="Vorschlagslisten">' in page
    assert 'class="tabs"' not in page
    assert page.count('<span class="tab-count">') >= 5
    assert '<div class="admin-layout">' in page


def test_the_more_menu_is_labelled_and_has_icons(admin: TestClient) -> None:
    page = admin.get("/tickets/").text
    start = page.index('class="portal-menu"')
    menu = page[start : page.index("</details>", start)]
    assert '>Mehr<span class="caret" aria-hidden="true">' in menu
    assert menu.count("<svg ") == 4  # „Berichte“ ist seit 3.30.0 eine Anwendung
    for entry in ("Vorschlagslisten", "Verwaltung", "API", "Info"):
        assert f"</svg>{entry}</a>" in menu


def test_the_user_page_sorts_apps_by_group(admin: TestClient) -> None:
    page = admin.get("/admin/users?open=anna&q=anna").text
    assert page.count('<p class="app-role-group muted small">') == 5
    assert page.count('<span class="app-role-name tone-') == len(APPS)
    assert "Berechtigungen</a>" in page
