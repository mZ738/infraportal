"""Einschränkung je Sachgebiet (Migration 134, ``teamrestrictions.py``, ``admin_team_scope.py``).

Der Schalter „eingeschränkt“ steht am Sachgebiet, nicht mehr am Benutzer. Eingeschränkt ist, wer
mindestens ein Sachgebiet hat und dessen Sachgebiete alle eingeschränkt sind: Ein offenes
Sachgebiet gewinnt. Ohne Sachgebiet ist niemand eingeschränkt, Admins nie.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings, load_settings
from infraportal.db import Database, latest_schema_version
from infraportal.repository import ROLE_ADMIN, ROLE_USER, Repository
from infraportal.suggestions import SuggestionStore
from infraportal.teamrestrictions import TeamRestrictions, limited
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, login, undo_ticket_reference

OTHER = "Ein-anderes-Passwort-2026!"
PAGE = "/admin/teams"


@dataclass
class World:
    client: TestClient
    settings: Settings
    database: Database
    users: Repository
    switches: TeamRestrictions

    def user(self, name: str, role: str = ROLE_USER, teams: tuple[str, ...] = ()) -> int:
        user = self.users.create_user(name, OTHER, role)
        if teams:
            self.users.set_teams(name, teams)
        return user.id

    def sign_in(self, name: str) -> None:
        self.client.cookies.clear()
        assert login(self.client, name, OTHER).status_code == 303, name

    def teams(self, name: str) -> tuple[str, ...] | None:
        """Worauf der Benutzer eingeschränkt ist; None = nicht eingeschränkt."""
        return next(row.teams for row in self.users.user_rows() if row.username == name)

    def audit(self) -> list[tuple[str, str, str]]:
        with self.database.connect() as conn:
            rows = conn.execute("SELECT actor, action, target FROM audit_log ORDER BY id")
            return [tuple(row) for row in rows if "Sachgebiet" in row["action"]]

    def save(self, **fields: str):
        token = csrf_from(self.client.get(PAGE).text)
        return self.client.post(PAGE, data={"csrf_token": token, **fields}, follow_redirects=False)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    settings = load_settings(base_env(tmp_path))
    database = Database(settings.database_path)
    database.migrate()
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as client:
        yield World(client, settings, database, Repository(database), TeamRestrictions(database))


def people(world: World) -> None:
    world.user("chef", ROLE_ADMIN, ("Team A",))
    world.user("anna", teams=("Team A",))
    world.user("bert", teams=("Team A", "Netz"))
    world.user("carl")


# --- Die Regel ------------------------------------------------------------------------------------


def test_new_teams_are_open_and_nobody_is_restricted(world: World) -> None:
    people(world)
    assert world.switches.all() == ()
    assert [world.teams(name) for name in ("chef", "anna", "bert", "carl")] == [None] * 4


def test_a_user_is_restricted_when_all_his_teams_are(world: World) -> None:
    people(world)
    assert world.switches.save({"Team A": True}, "chef") == ["Team A: eingeschränkt"]
    assert world.teams("anna") == ("Team A",)
    assert world.teams("bert") is None  # „Netz“ ist offen: Das offene Sachgebiet gewinnt.
    assert world.teams("carl") is None  # ohne Sachgebiet nie
    assert world.teams("chef") is None  # Admins nie

    assert world.switches.save({"Netz": True, "Team A": True}, "chef") == ["Netz: eingeschränkt"]
    assert world.teams("bert") == ("Netz", "Team A")

    assert world.switches.save({"Team A": False}, "chef") == ["Team A: offen"]
    assert world.teams("anna") is None
    assert world.teams("bert") is None
    assert world.switches.all() == ("Netz",)


def test_the_switch_ignores_case_and_spaces(world: World) -> None:
    world.user("anna", teams=("Team A",))
    assert world.switches.save({"  team a ": True}) == ["team a: eingeschränkt"]
    assert world.switches.is_restricted("TEAM A")
    assert world.teams("anna") == ("Team A",)
    assert world.switches.save({"Team A": True, "": True}) == []  # schon gesetzt, leer zählt nicht
    assert world.switches.save({"TEAM A": False}) == ["TEAM A: offen"]
    assert world.teams("anna") is None


def test_the_session_follows_the_switch(world: World) -> None:
    """Sitzung und Benutzerliste leiten aus derselben Stelle ab; es gilt ab der nächsten Seite."""
    world.user("anna", teams=("Team A",))
    world.sign_in("anna")
    assert "Du siehst nur Einträge dieser Sachgebiete" not in world.client.get("/account").text
    world.switches.save({"Team A": True})
    assert "Du siehst nur Einträge dieser Sachgebiete" in world.client.get("/account").text
    world.users.set_role("anna", ROLE_ADMIN)
    assert "Du siehst nur Einträge dieser Sachgebiete" not in world.client.get("/account").text


def test_the_preview_in_python_follows_the_same_rule() -> None:
    assert limited(["Team A"], ["team a"])
    assert limited(["Team A", "Netz"], ["Netz", "Team A", "Lager"])
    assert not limited(["Team A", "Netz"], ["Team A"])
    assert not limited([], ["Team A"])
    assert not limited(["  "], ["Team A"])


def test_a_renamed_team_keeps_its_switch(world: World) -> None:
    world.user("anna", teams=("Team A",))
    world.switches.save({"Team A": True})
    store = SuggestionStore(world.database, world.settings.enabled_apps)
    store.add("team", ["Team A"])
    store.rename("team", "Team A", "Grundbetrieb", apply_to_records=True)
    assert world.switches.all() == ("Grundbetrieb",)
    assert world.teams("anna") == ("Grundbetrieb",)


# --- Verwaltung → Sachgebiete ---------------------------------------------------------------------


def test_the_page_shows_switch_members_and_effect(world: World) -> None:
    people(world)
    world.switches.save({"Team A": True})
    world.sign_in("chef")
    page = world.client.get(PAGE).text
    assert "<h2>Sachgebiete</h2>" in page
    assert 'href="/admin/teams" aria-current="page"' in page
    assert "beim Update sind alle Sachgebiete offen" in page
    rows = page.split("<tbody>")[1].split("</tbody>")[0].split("</tr>")[:-1]
    assert len(rows) == 2
    netz, team_a = rows
    assert 'name="team:1" value="Team A"' in team_a
    assert 'name="restricted:1" value="1" checked>' in team_a
    assert '<td data-label="Mitglieder">3</td>' in team_a
    # Von drei Mitgliedern ist eines eingeschränkt: der Admin nie, bert hat ein offenes.
    assert "1 von 3 eingeschränkt" in team_a
    assert 'name="team:0" value="Netz"' in netz
    assert 'name="restricted:0" value="1">' in netz
    assert '<td data-label="Mitglieder">1</td>' in netz
    # Was „offen“ heißt, steht einmal im Text über der Tabelle, nicht in jeder Zeile.
    assert '<td data-label="Wirkung" class="muted small">offen</td>' in netz
    assert "Ein offenes Sachgebiet gewinnt, dann sieht die Person alles." in page
    assert "<script" not in page.split("</head>")[1]


def test_saving_sets_the_switches_and_is_logged(world: World) -> None:
    people(world)
    world.sign_in("chef")
    fields = {"team:0": "Team A", "team:1": "Netz"}
    answer = world.save(**fields, **{"restricted:0": "1"})
    assert (answer.status_code, answer.headers["location"]) == (303, f"{PAGE}?msg=team_scope_saved")
    assert "Die Einschränkung der Sachgebiete ist gespeichert." in (
        world.client.get(answer.headers["location"]).text
    )
    assert world.switches.all() == ("Team A",)
    assert world.teams("anna") == ("Team A",)

    # Unverändert gesendet: nichts zu tun, kein weiterer Eintrag.
    answer = world.save(**fields, **{"restricted:0": "1"})
    assert answer.headers["location"] == f"{PAGE}?msg=team_scope_unchanged"
    # Ohne Haken ist das Sachgebiet wieder offen; ein unbekanntes Sachgebiet wird nicht angelegt.
    answer = world.save(**fields, **{"team:2": "Erfunden", "restricted:2": "1"})
    assert answer.headers["location"] == f"{PAGE}?msg=team_scope_saved"
    assert world.switches.all() == ()
    assert world.audit() == [
        ("chef", "Einschränkung des Sachgebiets ändern", "Team A: eingeschränkt"),
        ("chef", "Einschränkung des Sachgebiets ändern", "Team A: offen"),
    ]


def test_only_admins_reach_the_page(world: World) -> None:
    people(world)
    world.sign_in("anna")
    token = csrf_from(world.client.get("/account").text)
    assert world.client.get(PAGE, follow_redirects=False).status_code == 403
    answer = world.client.post(
        PAGE,
        data={"csrf_token": token, "team:0": "Team A", "restricted:0": "1"},
        follow_redirects=False,
    )
    assert answer.status_code == 403
    assert world.switches.all() == ()
    # Auch ein Admin braucht das Token der Sitzung.
    world.sign_in("chef")
    answer = world.client.post(PAGE, data={"team:0": "Team A", "restricted:0": "1"})
    assert answer.status_code == 403
    assert world.switches.all() == ()


# --- Verwaltung → Benutzer ------------------------------------------------------------------------


def test_the_user_form_has_no_switch_and_names_the_effect(world: World) -> None:
    people(world)
    world.switches.save({"Team A": True})
    world.sign_in("chef")
    page = world.client.get("/admin/users").text
    assert 'name="scope"' not in page
    assert 'name="restricted"' not in page
    assert '<span class="tag warn">eingeschränkt auf Team A</span>' in page
    assert "<strong>Eingeschränkt auf Team A.</strong>" in page
    assert '<span class="tag">Mitglied: Netz, Team A</span>' in page
    assert "Mindestens eines seiner Sachgebiete ist offen." in page
    assert "Ohne Sachgebiet ist niemand eingeschränkt" in page
    assert '<a href="/admin/teams">Verwaltung → Sachgebiete</a>' in page


def test_setting_teams_of_a_user_never_restricts_by_itself(world: World) -> None:
    people(world)
    world.sign_in("chef")
    token = csrf_from(world.client.get("/admin/users").text)
    # Ein altes Formular mit der früheren Auswahl: Die Angabe zählt nicht mehr.
    data = {"csrf_token": token, "username": "carl", "team-1": "Netz", "scope": "restricted"}
    answer = world.client.post("/admin/users/teams", data=data, follow_redirects=False)
    assert answer.status_code == 303
    assert world.teams("carl") is None
    assert world.audit()[-1] == ("chef", "Sachgebiete des Benutzers setzen", "carl: Netz")
    with world.database.connect() as conn:
        assert conn.execute("SELECT SUM(teams_restricted) FROM users").fetchone()[0] == 0


# --- Migration ------------------------------------------------------------------------------------


def test_after_the_update_every_team_is_open_and_the_old_column_stays(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    database = Database(path)
    database.migrate()
    users = Repository(database)
    users.create_user("anna", OTHER, ROLE_USER)
    users.set_teams("anna", ("Team A",))
    with closing(sqlite3.connect(path)) as conn, conn:
        # Zurück auf den Stand vor 134: ohne die Tabelle, anna war am Benutzer eingeschränkt.
        conn.execute("DROP TABLE team_restrictions")
        conn.execute("UPDATE users SET teams_restricted = 1 WHERE username = 'anna'")
        undo_ticket_reference(conn)  # 138
        conn.execute("PRAGMA user_version = 133")

    Database(path).migrate()

    assert Database(path).schema_version() == latest_schema_version() >= 134
    assert TeamRestrictions(database).all() == ()
    row = next(row for row in users.user_rows() if row.username == "anna")
    assert (row.member_teams, row.teams) == (("Team A",), None)
    with closing(sqlite3.connect(path)) as conn:
        # Die alte Spalte bleibt stehen, mit ihrem Wert; gelesen wird sie nicht mehr.
        assert conn.execute("SELECT teams_restricted FROM users").fetchall() == [(1,)]
    # Erst der Schalter am Sachgebiet schränkt wieder ein.
    TeamRestrictions(database).save({"Team A": True})
    assert next(r.teams for r in users.user_rows() if r.username == "anna") == ("Team A",)
