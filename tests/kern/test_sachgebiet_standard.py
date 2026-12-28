"""Seit 4.6.0: Benutzerlisten der Verwaltung nach Sachgebiet und nach Lücken filtern, dazu
Standard-Berechtigungen je Sachgebiet (teamdefaults.py).

In der Berechtigungsvergabe lässt sich nach Sachgebiet filtern, auch nach Benutzern ohne
Sachgebiet oder Berechtigung; je Sachgebiet gibt es Standard-Berechtigungen. Die Standards
wirken beim Zuordnen und heben nur an; für bestehende Mitglieder gibt es einen Knopf mit Vorschau.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.db import Database
from infraportal.repository import ROLE_ADMIN, ROLE_USER, Repository
from infraportal.teamdefaults import TeamDefaults

from ..conftest import base_env, csrf_from, login
from .test_app_auswahl import OTHER, host_client
from .test_berechtigungen import form, roles

STANDARD = "/admin/team/standard"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return base_env(tmp_path)


@pytest.fixture
def database(env: dict[str, str]) -> Database:
    return Database(Path(env["DATABASE_PATH"]))


@pytest.fixture
def repository(database: Database) -> Repository:
    return Repository(database)


@pytest.fixture
def admin(env: dict[str, str], repository: Repository) -> Iterator[TestClient]:
    """anna: Sachgebiet Team A, Rolle in certmanager. bernd: Sachgebiet Netz, keine Rolle.
    carla: kein Sachgebiet, Rolle in firewall. dora: nichts. chef: Admin ohne Sachgebiet."""
    with host_client(env) as client:
        login(client)
        for name in ("anna", "bernd", "carla", "dora"):
            repository.create_user(name, OTHER, ROLE_USER, apps=[])
        repository.create_user("chef", OTHER, ROLE_ADMIN)
        repository.set_teams("anna", ("Team A",), restricted=False)
        repository.set_teams("bernd", ("Netz",), restricted=False)
        repository.set_app_role("anna", "certmanager", "viewer")
        repository.set_app_role("carla", "firewall", "user")
        yield client


def listed(page: str) -> set[str]:
    """Benutzernamen der Testkonten, die eine Seite der Verwaltung zeigt."""
    names = ("anna", "bernd", "carla", "dora", "chef")
    return {name for name in names if re.search(rf">{name}</(?:a|strong)>", page)}


@pytest.mark.parametrize("path", ["/admin/permissions", "/admin/users"])
def test_lists_filter_by_team(admin: TestClient, path: str) -> None:
    page = admin.get(path, params={"team": "team a"}).text
    assert listed(page) == {"anna"}
    assert '<option value="Team A" selected>' in page
    assert '<option value="Netz">' in page
    assert "Sachgebiet Team A" in page
    assert listed(admin.get(path).text) >= {"anna", "bernd", "carla", "dora", "chef"}


@pytest.mark.parametrize("path", ["/admin/permissions", "/admin/users"])
@pytest.mark.parametrize(
    ("gap", "expected"),
    [
        ("sachgebiet", {"carla", "dora", "chef", "admin"}),
        ("berechtigung", {"bernd", "dora"}),
        ("beides", {"dora"}),
        ("eins", {"bernd", "carla", "dora", "chef", "admin"}),
    ],
)
def test_lists_show_who_lacks_team_or_role(
    admin: TestClient, path: str, gap: str, expected: set[str]
) -> None:
    """Admins haben immer alle Anwendungen und zählen nie als „ohne Berechtigung“."""
    page = admin.get(path, params={"ohne": gap}).text
    assert listed(page) == expected - {"admin"}
    # „sachgebiet“ hieß der Wert bis 4.x und gilt in Lesezeichen weiter.
    assert f'<option value="{gap.replace("sachgebiet", "team")}" selected>' in page


def test_unknown_filter_values_show_everyone(admin: TestClient) -> None:
    page = admin.get("/admin/users", params={"ohne": "alles"}).text
    assert listed(page) >= {"anna", "dora"}
    assert listed(admin.get("/admin/users", params={"team": "Gibt es nicht"}).text) == set()


def test_filters_survive_saving(admin: TestClient, repository: Repository) -> None:
    data = form(admin, "/admin/permissions?team=Netz&ohne=berechtigung")
    assert data["team"] == "Netz"
    assert data["ohne"] == "berechtigung"
    index = next(key.split(":")[1] for key, value in data.items() if value == "bernd")
    data[f"role:{index}:firewall"] = "viewer"
    response = admin.post("/admin/permissions", data=data, follow_redirects=False)
    assert response.status_code == 303
    assert "team=Netz" in response.headers["location"]
    assert "ohne=berechtigung" in response.headers["location"]
    assert roles(repository, "bernd") == {"firewall": "viewer"}

    page = admin.get("/admin/users?team=Netz&open=bernd").text
    assert '<input type="hidden" name="list_team" value="Netz">' in page
    token = csrf_from(page)
    response = admin.post(
        "/admin/users/app-role",
        data={
            "csrf_token": token,
            "username": "bernd",
            "app": "firewall",
            "role": "user",
            "list_q": "",
            "list_page": "1",
            "list_team": "Netz",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "team=Netz" in response.headers["location"]


def save_defaults(client: TestClient, team: str, **wanted: str) -> None:
    data = form(client, STANDARD)
    index = next(key.split(":")[1] for key, value in data.items() if value == team)
    for app, role in wanted.items():
        data[f"role:{index}:{app}"] = role
    response = client.post(STANDARD, data=data, follow_redirects=False)
    assert response.status_code == 303, response.text


def test_defaults_are_saved_without_touching_members(
    admin: TestClient, repository: Repository, database: Database
) -> None:
    page = admin.get(STANDARD).text
    assert "Standard-Berechtigungen speichern" in page
    assert ">Team A" in page
    assert ">Netz" in page
    save_defaults(admin, "Team A", certmanager="user", firewall="viewer")
    assert TeamDefaults(database).all() == {"Team A": {"certmanager": "user", "firewall": "viewer"}}
    assert roles(repository, "anna") == {"certmanager": "viewer"}
    page = admin.get(STANDARD).text
    assert "Auf Mitglieder anwenden</a> (1 von 1)" in page
    assert "Standard-Berechtigungen des Sachgebiets ändern" in admin.get("/admin/audit").text

    save_defaults(admin, "Team A", firewall="none")
    assert TeamDefaults(database).all() == {"Team A": {"certmanager": "user"}}


def set_teams(client: TestClient, username: str, *teams: str) -> str:
    token = csrf_from(client.get("/admin/users").text)
    data = {"csrf_token": token, "username": username, "list_q": "", "list_page": "1"}
    data.update({f"team-{number}": team for number, team in enumerate(teams, 1)})
    response = client.post("/admin/users/teams", data=data, follow_redirects=False)
    assert response.status_code == 303, response.text
    return response.headers["location"]


def test_a_new_team_brings_its_roles_and_only_raises(
    admin: TestClient, repository: Repository
) -> None:
    save_defaults(admin, "Team A", certmanager="viewer", firewall="viewer")
    save_defaults(admin, "Netz", firewall="user")
    # carla hat firewall=user: Team A gibt nur Lesen vor und stuft sie nicht herab.
    assert "msg=user_teams_set_roles" in set_teams(admin, "carla", "Team A")
    assert roles(repository, "carla") == {"certmanager": "viewer", "firewall": "user"}
    assert "Standard-Berechtigungen des Sachgebiets eintragen" in admin.get("/admin/audit").text
    # Zwei neue Sachgebiete zusammen: je Anwendung die höhere Rolle.
    set_teams(admin, "dora", "Team A", "Netz")
    assert roles(repository, "dora") == {"certmanager": "viewer", "firewall": "user"}
    # Entfällt das Sachgebiet, bleiben die Rollen stehen.
    assert "msg=user_teams_set&" in set_teams(admin, "dora") + "&"
    assert roles(repository, "dora") == {"certmanager": "viewer", "firewall": "user"}


def test_keeping_a_team_does_not_apply_again(admin: TestClient, repository: Repository) -> None:
    """anna gehört schon zu Team A: Ein späterer Standard wirkt bei ihr erst über den Knopf."""
    save_defaults(admin, "Team A", firewall="user")
    assert "msg=user_teams_set&" in set_teams(admin, "anna", "Team A") + "&"
    assert roles(repository, "anna") == {"certmanager": "viewer"}
    # Admins bekommen nichts eingetragen, sie haben ohnehin alles.
    set_teams(admin, "chef", "Team A")
    with_role = {row.username: row.app_roles for row in repository.user_rows()}
    assert with_role["chef"] == ()


def test_preview_then_apply_to_members(admin: TestClient, repository: Repository) -> None:
    repository.set_teams("carla", ("Team A",), restricted=False)
    repository.set_teams("chef", ("Team A",), restricted=False)
    save_defaults(admin, "Team A", certmanager="user", firewall="viewer")
    preview = admin.get(STANDARD + "/anwenden", params={"team": "team a"})
    assert preview.status_code == 200
    # anna: certmanager Lesen -> Benutzer und firewall neu; carla: nur certmanager (firewall
    # hat sie höher); chef ist Admin und fehlt.
    assert "2 von 3 Mitgliedern bekämen eine höhere Rolle" in preview.text
    assert preview.text.count('data-label="Neu"') == 3
    assert "chef" not in re.sub(r"<nav.*?</nav>", "", preview.text, flags=re.S)
    assert roles(repository, "anna") == {"certmanager": "viewer"}

    token = csrf_from(preview.text)
    response = admin.post(
        STANDARD + "/anwenden", data={"csrf_token": token, "team": "Team A"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert "msg=team_defaults_applied" in response.headers["location"]
    assert roles(repository, "anna") == {"certmanager": "user", "firewall": "viewer"}
    assert roles(repository, "carla") == {"certmanager": "user", "firewall": "user"}

    again = admin.get(STANDARD + "/anwenden", params={"team": "Team A"}).text
    assert "Alle 3 Mitglieder haben schon mindestens die Vorgaben" in again
    response = admin.post(
        STANDARD + "/anwenden", data={"csrf_token": token, "team": "Team A"}, follow_redirects=False
    )
    assert "msg=team_defaults_nothing" in response.headers["location"]
    assert admin.get(STANDARD + "/anwenden", params={"team": "Unbekannt"}).status_code == 404


def test_only_admins_and_only_with_token(env: dict[str, str], repository: Repository) -> None:
    with host_client(env) as client:
        login(client)
        repository.create_user("erik", OTHER, ROLE_USER, apps=[])
        repository.set_teams("erik", ("Team A",), restricted=False)
        assert client.post(STANDARD, data={"csrf_token": "falsch"}).status_code == 403
        assert (
            client.post(
                STANDARD + "/anwenden", data={"csrf_token": "falsch", "team": "Team A"}
            ).status_code
            == 403
        )
    with host_client(env) as client:
        login(client, "erik", OTHER)
        for path in (STANDARD, STANDARD + "/anwenden?team=Team A"):
            response = client.get(path, follow_redirects=False)
            assert response.status_code in (303, 403), path
