"""Sachgebiet anfragen (Migration 133, ``teamrequests.py``, ``web/team_requests.py``).

Wer keinem Sachgebiet angehört, fragt eines an: im Einrichtungs-Dialog oder im Konto. Mitglieder
des Sachgebiets und Admins genehmigen oder lehnen ab. Die Genehmigung ordnet zu und trägt die
Standard-Berechtigungen des Sachgebiets ein. Ob die Person damit eingeschränkt ist, folgt aus dem
Schalter des Sachgebiets (``teamrestrictions.py``, ``test_sachgebiet_schalter.py``).
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings, load_settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.repository import ROLE_ADMIN, ROLE_USER, ROLE_VIEWER, Repository
from infraportal.setupsteps import DESIGN, STEPS, TEAM, WELCOME, SetupSteps
from infraportal.teamdefaults import TeamDefaults
from infraportal.teamrequests import (
    APPROVED,
    EXPIRED,
    OPEN,
    REJECTED,
    WITHDRAWN,
    OpenRequestError,
    TeamRequests,
)
from infraportal.teamrestrictions import TeamRestrictions
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, login, undo_ticket_reference

OTHER = "Ein-anderes-Passwort-2026!"
SETUP = "/account/setup"
PAGE = "/account/anfragen"
ASK = "/account/team/anfragen"
WITHDRAW = "/account/team/zurueckziehen"


@dataclass
class World:
    client: TestClient
    settings: Settings
    database: Database
    users: Repository
    steps: SetupSteps
    requests: TeamRequests

    def user(
        self,
        name: str,
        role: str = ROLE_USER,
        apps: tuple[str, ...] = (),
        teams: tuple[str, ...] = (),
        *,
        fresh: bool = False,
    ) -> int:
        """Legt ein Konto an. ``fresh``: Der Einrichtungs-Dialog steht ihm noch bevor."""
        user = self.users.create_user(name, OTHER, role, apps=list(apps))
        if teams:
            self.users.set_teams(name, teams)
        if fresh:
            self.steps.forget(user.id)
        return user.id

    def sign_in(self, name: str) -> str:
        self.client.cookies.clear()
        answer = login(self.client, name, OTHER)
        assert answer.status_code == 303, name
        return answer.headers["location"]

    def post(self, path: str, **data: str):
        data.setdefault("csrf_token", csrf_from(self.client.get("/account").text))
        return self.client.post(path, data=data, follow_redirects=False)

    def audit(self) -> list[tuple[str, str, str]]:
        with self.database.connect() as conn:
            rows = conn.execute("SELECT actor, action, target FROM audit_log ORDER BY id")
            return [tuple(row) for row in rows if "Sachgebiet" in row["action"]]

    def row(self, name: str):
        return next(row for row in self.users.user_rows() if row.username == name)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    settings = load_settings(base_env(tmp_path))
    database = Database(settings.database_path)
    database.migrate()
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as client:
        yield World(
            client,
            settings,
            database,
            Repository(database),
            SetupSteps(database),
            TeamRequests(database),
        )


def step_names(page: str) -> list[str]:
    block = page[page.index('<nav class="setup-progress"') : page.index("</nav>")]
    return re.findall(r'<span class="setup-name">([^<]+)', block)


def options(page: str) -> list[str]:
    start = page.index('<select id="field-team"')
    block = page[start : page.index("</select>", start)]
    return re.findall(r'<option value="([^"]+)">', block)


# --- Schritt im Einrichtungs-Dialog ---------------------------------------------------------------


def test_a_new_user_chooses_a_team_between_welcome_and_design(world: World) -> None:
    world.user("mia", teams=("Netz",))
    world.user("otto", teams=("Betrieb",))
    anna = world.user("anna", fresh=True)

    assert world.sign_in("anna") == f"{SETUP}/welcome"
    welcome = world.client.get(f"{SETUP}/welcome").text
    assert step_names(welcome) == ["Willkommen", "Sachgebiet", "Design"]
    assert "Im nächsten Schritt kannst du eines anfragen." in welcome
    assert f'<a class="button primary" href="{SETUP}/team">Weiter</a>' in welcome

    page = world.client.get(f"{SETUP}/team").text
    assert "<title>Einrichtung: Sachgebiet (Schritt 2 von 3)" in page
    assert "<h1>Dein Sachgebiet</h1>" in page
    assert options(page) == ["Betrieb", "Netz"]  # eine Auswahl, kein Freitext
    assert 'name="team" required' in page
    assert f'<a class="button" href="{SETUP}/design">Später</a>' in page
    assert "Anfragen und weiter</button>" in page
    assert "<script" not in page
    assert " style=" not in page

    answer = world.post(f"{SETUP}/team", team="Netz", next="")
    assert answer.status_code == 303
    assert answer.headers["location"] == f"{SETUP}/design?msg=team_requested"
    assert "Die Anfrage ist gestellt." in world.client.get(answer.headers["location"]).text
    found = world.requests.open_for(anna)
    assert found is not None
    assert (found.team, found.status) == ("Netz", OPEN)
    assert world.audit() == [("anna", "Sachgebiet anfragen", "anna: Netz")]
    # Die Anfrage allein ändert nichts am Konto.
    assert world.row("anna").member_teams == ()

    # Zurück auf den Schritt: der Stand statt des Formulars.
    page = world.client.get(f"{SETUP}/team").text
    assert "Deine Anfrage für <strong>Netz</strong> wartet auf Genehmigung" in page
    assert '<select id="field-team"' not in page
    assert f'<a class="button primary" href="{SETUP}/design">Weiter</a>' in page


def test_the_step_blocks_nothing_and_is_offered_once(world: World) -> None:
    world.user("mia", teams=("Netz",))
    anna = world.user("anna", fresh=True)
    world.sign_in("anna")
    for step in (WELCOME, TEAM, DESIGN):
        assert world.client.get(f"{SETUP}/{step}").status_code == 200
    # „Später“ ist ein Link: Es gibt keine Anfrage, und nichts wird erneut angeboten.
    assert world.requests.open_for(anna) is None
    assert world.steps.shown(anna) == {WELCOME, TEAM, DESIGN}
    assert world.sign_in("anna") == "/"
    assert world.client.get("/").status_code == 200


def test_who_does_not_get_the_step(world: World) -> None:
    # Ohne ein einziges Sachgebiet gibt es nichts zu wählen.
    world.user("anna", fresh=True)
    world.sign_in("anna")
    assert step_names(world.client.get(f"{SETUP}/welcome").text) == ["Willkommen", "Design"]
    assert world.client.get(f"{SETUP}/team", follow_redirects=False).status_code == 303
    answer = world.post(f"{SETUP}/team", team="Netz", next="")
    assert answer.status_code == 404

    world.user("mia", teams=("Netz",))
    # Wer schon ein Sachgebiet hat, und Admins: kein Schritt.
    world.user("ben", teams=("Netz",), fresh=True)
    world.sign_in("ben")
    assert step_names(world.client.get(f"{SETUP}/welcome").text) == ["Willkommen", "Design"]
    world.user("chef", ROLE_ADMIN, fresh=True)
    world.sign_in("chef")
    assert "Sachgebiet" not in step_names(world.client.get(f"{SETUP}/welcome").text)


def test_an_existing_user_without_a_team_is_asked_once(world: World) -> None:
    world.user("mia", teams=("Netz",))
    anna = world.user("anna", fresh=True)
    for step in world.steps.offer(anna, (WELCOME, DESIGN)):
        world.steps.mark_shown(anna, step)  # wie ein Konto aus der Zeit vor dem Schritt

    assert world.sign_in("anna") == f"{SETUP}/team"
    page = world.client.get(f"{SETUP}/team").text
    assert '<p class="setup-count">Schritt 1 von 1</p>' in page
    assert "Anfragen und fertig</button>" in page
    assert world.sign_in("anna") == "/"


def test_an_open_request_from_the_account_makes_the_step_unnecessary(world: World) -> None:
    world.user("mia", teams=("Netz",))
    anna = world.user("anna")
    world.sign_in("anna")
    assert world.post(ASK, team="Netz").headers["location"].startswith("/account?msg=team_req")
    world.steps.forget(anna)
    for step in world.steps.offer(anna, (WELCOME, DESIGN)):
        world.steps.mark_shown(anna, step)
    assert world.sign_in("anna") == "/"


def test_only_a_known_team_is_accepted(world: World) -> None:
    world.user("mia", teams=("Netz",))
    anna = world.user("anna", fresh=True)
    world.sign_in("anna")
    world.client.get(f"{SETUP}/welcome")

    refused = world.post(f"{SETUP}/team", team="Erfunden", next="")
    assert refused.status_code == 400
    assert "<title>Fehler: Einrichtung: Sachgebiet" in refused.text
    assert "Bitte ein Sachgebiet aus der Liste wählen." in refused.text
    assert world.post(ASK, team="").headers["location"] == (
        "/account?msg=team_request_invalid#team"
    )
    assert world.requests.open_for(anna) is None
    assert world.audit() == []

    # Die Schreibweise der Liste gilt, nicht die des Formulars.
    assert world.post(ASK, team="  netz ").status_code == 303
    found = world.requests.open_for(anna)
    assert found is not None
    assert found.team == "Netz"


# --- Konto: Stand, Rückzug, erneut anfragen -------------------------------------------------------


def test_the_account_shows_the_state_and_lets_withdraw_and_choose_again(world: World) -> None:
    world.user("mia", teams=("Netz",))
    world.user("otto", teams=("Betrieb",))
    anna = world.user("anna")
    world.sign_in("anna")

    page = world.client.get("/account").text
    assert '<a id="tab-team" href="#team"' in page
    assert "Du gehörst noch keinem Sachgebiet an." in page
    assert options(page) == ["Betrieb", "Netz"]

    assert world.post(ASK, team="Netz").headers["location"] == ("/account?msg=team_requested#team")
    page = world.client.get("/account").text
    assert "Deine Anfrage für <strong>Netz</strong> wartet auf Genehmigung" in page
    assert f'<form method="post" action="{WITHDRAW}"' in page
    assert '<select id="field-team"' not in page

    # Höchstens eine offene Anfrage, auch am Formular vorbei.
    assert world.post(ASK, team="Betrieb").headers["location"] == (
        "/account?msg=team_request_open#team"
    )
    with pytest.raises(OpenRequestError):
        world.requests.create(anna, "Betrieb")

    assert world.post(WITHDRAW).headers["location"] == "/account?msg=team_withdrawn#team"
    assert world.requests.open_for(anna) is None
    assert world.post(WITHDRAW).headers["location"] == ("/account?msg=team_withdraw_none#team")
    page = world.client.get("/account").text
    assert "Deine letzte Anfrage für <strong>Netz</strong>: zurückgezogen" in page
    assert world.post(ASK, team="Betrieb").status_code == 303
    latest = world.requests.latest_for(anna)
    assert latest is not None
    assert (latest.team, latest.status) == ("Betrieb", OPEN)
    assert world.audit() == [
        ("anna", "Sachgebiet anfragen", "anna: Netz"),
        ("anna", "Anfrage auf Sachgebiet zurückziehen", "anna: Netz"),
        ("anna", "Sachgebiet anfragen", "anna: Betrieb"),
    ]
    # Der Rückzug ist die eigene Entscheidung: keine Meldung darüber.
    assert "ist verfallen" not in world.client.get("/").text


def test_members_and_admins_cannot_ask(world: World) -> None:
    world.user("mia", teams=("Netz",))
    world.user("chef", ROLE_ADMIN)
    for name in ("mia", "chef"):
        world.sign_in(name)
        assert world.post(ASK, team="Netz").headers["location"] == (
            "/account?msg=team_request_member#team"
        )
        assert '<select id="field-team"' not in world.client.get("/account").text
    with world.database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM team_requests").fetchone()[0] == 0


# --- Entscheiden ----------------------------------------------------------------------------------


def test_a_member_approves_and_the_person_gets_team_restriction_and_defaults(
    world: World,
) -> None:
    mia = world.user("mia", ROLE_VIEWER, apps=("tasks",), teams=("Netz",))
    anna = world.user("anna", apps=("tickets",))
    TeamDefaults(world.database).save(
        {"Netz": {"tasks": ROLE_USER, "tickets": ROLE_VIEWER}}, ["tasks", "tickets"]
    )
    world.sign_in("anna")
    world.post(ASK, team="Netz")
    number = world.requests.open_for(anna)
    assert number is not None

    world.sign_in("mia")
    home = world.client.get("/").text
    assert (
        f'<a href="{PAGE}" class="portal-requests" title="Anfragen auf ein Sachgebiet: 1 offen">'
        in home
    )
    assert 'class="portal-requests"' in world.client.get("/tasks/").text  # auch in Anwendungen
    page = world.client.get(PAGE).text
    assert "<h1>Anfragen auf ein Sachgebiet</h1>" in page
    assert "<strong>anna</strong>" in page
    assert "möchte zum Sachgebiet <strong>Netz</strong>" in page
    assert 'class="portal-requests" aria-current="page"' in page
    assert f'<form method="post" action="{PAGE}/genehmigen" class="keep-writable">' in page
    assert f'<form method="post" action="{PAGE}/ablehnen"' in page
    assert "<script" not in page.split("</head>")[1]

    # Auch wer sonst nur liest, entscheidet für sein Sachgebiet.
    answer = world.post(f"{PAGE}/genehmigen", id=str(number.id))
    assert (answer.status_code, answer.headers["location"]) == (303, f"{PAGE}?msg=team_approved")
    done = world.client.get(answer.headers["location"]).text
    assert "Die Anfrage ist genehmigt." in done
    assert "Es gibt keine offene Anfrage" in done
    assert "portal-requests" not in done  # ohne offene Anfragen kein Einstieg
    assert world.requests.count_for(mia) == 0

    row = world.row("anna")
    assert row.member_teams == ("Netz",)
    assert row.teams is None  # „Netz“ ist offen: zugeordnet, nicht eingeschränkt
    # Nur anheben: Aufgaben kommt dazu, Tickets bleibt „Benutzer“ und wird nicht herabgestuft.
    assert dict(row.app_roles) == {"tasks": ROLE_USER, "tickets": ROLE_USER}
    closed = world.requests.get(number.id)
    assert closed is not None
    assert (closed.status, closed.decided_by) == (APPROVED, "mia")
    assert world.audit() == [
        ("anna", "Sachgebiet anfragen", "anna: Netz"),
        ("mia", "Anfrage auf Sachgebiet genehmigen", "anna: Netz"),
        ("mia", "Standard-Berechtigungen des Sachgebiets eintragen", "anna: tasks=user"),
    ]

    # Die Person erfährt es auf der nächsten Seite, genau einmal.
    world.sign_in("anna")
    first = world.client.get("/").text
    assert "Deine Anfrage ist genehmigt (von mia)" in first
    assert "Du gehörst jetzt zum Sachgebiet <strong>Netz</strong>" in first
    assert "Deine Anfrage ist genehmigt" not in world.client.get("/").text
    account = world.client.get("/account").text
    assert "Du gehörst zu: <strong>Netz</strong>.</p>" in account
    assert "Du siehst nur Einträge" not in account


def test_approval_into_a_restricted_team_restricts(world: World) -> None:
    """Die Genehmigung ordnet nur zu; eingeschränkt ist die Person, weil das Sachgebiet es ist."""
    world.user("mia", teams=("Netz",))
    TeamRestrictions(world.database).save({"Netz": True}, "chef")
    anna = world.user("anna")
    found = world.requests.create(anna, "Netz")
    world.sign_in("mia")  # selbst eingeschränkt, entscheidet trotzdem für ihr Sachgebiet
    assert world.row("mia").teams == ("Netz",)
    assert world.post(f"{PAGE}/genehmigen", id=str(found.id)).status_code == 303
    row = world.row("anna")
    assert (row.member_teams, row.teams) == (("Netz",), ("Netz",))
    world.sign_in("anna")
    assert "Du gehörst zu: <strong>Netz</strong>. Du siehst nur Einträge" in (
        world.client.get("/account").text
    )
    # Der Schalter wirkt sofort auf beide: Wird „Netz“ wieder offen, sehen sie alles.
    TeamRestrictions(world.database).save({"Netz": False}, "chef")
    assert (world.row("anna").teams, world.row("mia").teams) == (None, None)


def test_without_defaults_the_approval_only_assigns(world: World) -> None:
    world.user("chef", ROLE_ADMIN)
    world.user("mia", teams=("Netz",))
    anna = world.user("anna")
    world.sign_in("anna")
    world.post(ASK, team="Netz")
    found = world.requests.open_for(anna)
    assert found is not None
    world.sign_in("chef")
    assert world.post(f"{PAGE}/genehmigen", id=str(found.id)).status_code == 303
    row = world.row("anna")
    assert (row.member_teams, row.teams, row.app_roles) == (("Netz",), None, ())
    assert [entry[1] for entry in world.audit()] == [
        "Sachgebiet anfragen",
        "Anfrage auf Sachgebiet genehmigen",
    ]


def test_a_rejection_carries_a_reason_and_allows_asking_again(world: World) -> None:
    world.user("mia", teams=("Netz",))
    anna = world.user("anna")
    world.sign_in("anna")
    world.post(ASK, team="Netz")
    found = world.requests.open_for(anna)
    assert found is not None

    world.sign_in("mia")
    answer = world.post(f"{PAGE}/ablehnen", id=str(found.id), reason="  Gehört zum   Betrieb ")
    assert answer.headers["location"] == f"{PAGE}?msg=team_rejected"
    closed = world.requests.get(found.id)
    assert closed is not None
    assert (closed.status, closed.reason, closed.decided_by) == (
        REJECTED,
        "Gehört zum Betrieb",
        "mia",
    )
    assert world.row("anna").member_teams == ()
    assert world.audit()[-1] == (
        "mia",
        "Anfrage auf Sachgebiet ablehnen",
        "anna: Netz; Grund: Gehört zum Betrieb",
    )

    world.sign_in("anna")
    first = world.client.get("/account").text
    assert "wurde abgelehnt (von mia). Grund: Gehört zum Betrieb." in first
    again = world.client.get("/account").text
    assert "wurde abgelehnt (von mia)" not in again
    assert "Deine letzte Anfrage für <strong>Netz</strong>: abgelehnt" in again
    assert "Grund: Gehört zum Betrieb." in again
    # Erneut anfragen, auch dasselbe Sachgebiet.
    assert world.post(ASK, team="Netz").headers["location"] == ("/account?msg=team_requested#team")
    assert world.requests.open_for(anna) is not None


def test_who_may_decide(world: World) -> None:
    chef = world.user("chef", ROLE_ADMIN)
    mia = world.user("mia", teams=("Netz",))
    world.users.set_teams("mia", ("Netz",), restricted=True)  # eingeschränkt, aber Mitglied
    otto = world.user("otto", teams=("Betrieb",))
    gesperrt = world.user("gerd", teams=("Netz",))
    world.users.set_disabled("gerd", True)
    anna = world.user("anna")
    found = world.requests.create(anna, "Netz")

    assert [item.id for item in world.requests.decidable(mia)] == [found.id]
    assert [item.id for item in world.requests.decidable(chef)] == [found.id]
    assert world.requests.decidable(otto) == []
    assert world.requests.decidable(gesperrt) == []
    assert world.requests.decidable(anna) == []
    assert (world.requests.count_for(mia), world.requests.count_for(otto)) == (1, 0)

    # Fremdes Sachgebiet, gesperrt, die eigene Anfrage: nichts geschieht.
    for stranger in (otto, gesperrt, anna):
        assert world.requests.decide(found.id, stranger, APPROVED) is None
    world.sign_in("otto")
    home = world.client.get("/").text
    assert "portal-requests" not in home
    assert "anna" not in world.client.get(PAGE).text
    for action in ("genehmigen", "ablehnen"):
        answer = world.post(f"{PAGE}/{action}", id=str(found.id))
        assert answer.headers["location"] == f"{PAGE}?msg=team_request_gone"
    world.sign_in("anna")
    assert world.post(f"{PAGE}/genehmigen", id=str(found.id)).headers["location"] == (
        f"{PAGE}?msg=team_request_gone"
    )
    still = world.requests.get(found.id)
    assert still is not None
    assert still.status == OPEN
    assert world.row("anna").member_teams == ()

    # Wer das Sachgebiet verliert, entscheidet nicht mehr; ein Admin immer.
    world.users.set_teams("mia", ("Betrieb",))
    world.users.set_teams("gerd", ("Netz",))  # das Sachgebiet bleibt bekannt
    assert world.requests.decide(found.id, mia, APPROVED) is None
    world.sign_in("chef")
    assert 'title="Anfragen auf ein Sachgebiet: 1 offen"' in world.client.get("/").text
    assert world.post(f"{PAGE}/genehmigen", id=str(found.id)).headers["location"] == (
        f"{PAGE}?msg=team_approved"
    )
    assert world.row("anna").member_teams == ("Netz",)


def test_a_team_without_members_is_decided_by_admins_only(world: World) -> None:
    chef = world.user("chef", ROLE_ADMIN)
    mia = world.user("mia", teams=("Netz",))
    world.user("anna")
    TeamDefaults(world.database).save({"Lager": {"tasks": ROLE_VIEWER}}, ["tasks"])
    world.sign_in("anna")
    assert options(world.client.get("/account").text) == ["Lager", "Netz"]
    world.post(ASK, team="Lager")
    assert (world.requests.count_for(mia), world.requests.count_for(chef)) == (0, 1)
    assert len(world.requests.decidable(chef)) == 1


def test_a_second_decision_has_no_effect(world: World) -> None:
    world.user("chef", ROLE_ADMIN)
    mia = world.user("mia", teams=("Netz",))
    anna = world.user("anna", apps=("tasks",))
    world.users.set_app_role("anna", "tasks", ROLE_VIEWER)
    TeamDefaults(world.database).save({"Netz": {"tasks": ROLE_USER}}, ["tasks"])
    found = world.requests.create(anna, "Netz")

    world.sign_in("chef")
    token = csrf_from(world.client.get(PAGE).text)
    first = world.post(f"{PAGE}/genehmigen", id=str(found.id), csrf_token=token)
    assert first.headers["location"] == f"{PAGE}?msg=team_approved"
    before = world.audit()
    # Das zweite Formular war noch offen: dieselbe Anfrage noch einmal, dann abgelehnt.
    second = world.post(f"{PAGE}/genehmigen", id=str(found.id), csrf_token=token)
    assert second.headers["location"] == f"{PAGE}?msg=team_request_gone"
    third = world.post(f"{PAGE}/ablehnen", id=str(found.id), reason="doch nicht")
    assert third.headers["location"] == f"{PAGE}?msg=team_request_gone"
    assert "Die Anfrage ist nicht mehr offen" in world.client.get(third.headers["location"]).text
    assert world.requests.decide(found.id, mia, REJECTED) is None

    closed = world.requests.get(found.id)
    assert closed is not None
    assert (closed.status, closed.decided_by, closed.reason) == (APPROVED, "chef", "")
    assert world.audit() == before
    assert dict(world.row("anna").app_roles) == {"tasks": ROLE_USER}
    # Unbekannte und unlesbare Nummern.
    for number in ("999", "", "abc", "1" * 12):
        assert world.post(f"{PAGE}/genehmigen", id=number).headers["location"] == (
            f"{PAGE}?msg=team_request_gone"
        )


def test_teams_given_by_an_admin_in_the_meantime_are_kept(world: World) -> None:
    world.user("chef", ROLE_ADMIN)
    world.user("mia", teams=("Netz",))
    world.user("otto", teams=("Betrieb",))
    anna = world.user("anna")
    found = world.requests.create(anna, "Netz")
    # Inzwischen ordnet ein Admin zu: Das bleibt, Netz kommt dazu.
    world.users.set_teams("anna", ("Betrieb",), leads=("Betrieb",))
    world.sign_in("mia")
    assert world.post(f"{PAGE}/genehmigen", id=str(found.id)).status_code == 303
    row = world.row("anna")
    assert (row.member_teams, row.teams, row.lead_teams) == (
        ("Betrieb", "Netz"),
        None,
        ("Betrieb",),
    )


def test_a_request_for_a_vanished_team_expires(world: World) -> None:
    world.user("chef", ROLE_ADMIN)
    world.user("mia", teams=("Altbau",))
    world.user("otto", teams=("Netz",))
    anna = world.user("anna")
    found = world.requests.create(anna, "Altbau")
    world.users.set_teams("mia", ("Netz",))  # „Altbau“ hat niemand mehr: Es ist nicht mehr bekannt

    world.sign_in("chef")
    # Genehmigen geht nicht mehr, und die Seite zeigt die Anfrage nicht.
    assert world.post(f"{PAGE}/genehmigen", id=str(found.id)).headers["location"] == (
        f"{PAGE}?msg=team_request_gone"
    )
    assert "Es gibt keine offene Anfrage" in world.client.get(PAGE).text
    closed = world.requests.get(found.id)
    assert closed is not None
    assert closed.status == EXPIRED
    assert world.row("anna").member_teams == ()
    assert world.audit() == [
        (
            "System",
            "Anfrage auf Sachgebiet verfallen",
            "anna: Altbau (Sachgebiet gibt es nicht mehr)",
        )
    ]

    world.sign_in("anna")
    page = world.client.get("/account").text
    assert "Deine Anfrage für das Sachgebiet <strong>Altbau</strong> ist verfallen" in page
    assert options(page) == ["Netz"]
    assert world.post(ASK, team="Netz").status_code == 303


# --- Sicherheit und Daten -------------------------------------------------------------------------


def test_every_post_needs_login_and_csrf_token(world: World) -> None:
    world.user("mia", teams=("Netz",))
    anna = world.user("anna")
    found = world.requests.create(anna, "Netz")
    paths = (f"{PAGE}/genehmigen", f"{PAGE}/ablehnen", ASK, WITHDRAW, f"{SETUP}/team")

    world.client.cookies.clear()
    assert world.client.get(PAGE, follow_redirects=False).headers["location"].startswith("/login")
    for path in paths:
        answer = world.client.post(path, data={"id": str(found.id)}, follow_redirects=False)
        assert answer.status_code in (303, 403), path
        if answer.status_code == 303:
            assert answer.headers["location"].startswith("/login"), path

    world.sign_in("mia")
    for path in paths:
        refused = world.client.post(
            path, data={"id": str(found.id), "team": "Netz", "csrf_token": "falsch"}
        )
        assert refused.status_code == 403, path
    still = world.requests.get(found.id)
    assert still is not None
    assert still.status == OPEN


def test_deleting_the_user_removes_the_requests(world: World) -> None:
    world.user("mia", teams=("Netz",))
    anna = world.user("anna")
    world.requests.create(anna, "Netz")
    world.requests.withdraw(anna)
    world.requests.create(anna, "Netz")
    world.users.delete_user("anna")
    with world.database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM team_requests").fetchone()[0] == 0


def test_the_store_knows_only_two_decisions(world: World) -> None:
    mia = world.user("mia", teams=("Netz",))
    anna = world.user("anna")
    found = world.requests.create(anna, "Netz")
    for status in (OPEN, WITHDRAWN, EXPIRED, "x"):
        with pytest.raises(ValueError, match="Unbekannte Entscheidung"):
            world.requests.decide(found.id, mia, status)
    with pytest.raises(ValueError, match="Sachgebiet fehlt"):
        world.requests.create(mia, "  ")


def test_migration_133_adds_requests_and_the_step_and_keeps_everything(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    database = Database(path)
    database.migrate()
    repository = Repository(database)
    anna = repository.create_user("anna", OTHER, ROLE_USER, apps=["tasks"]).id
    steps = SetupSteps(database)
    steps.forget(anna)
    steps.offer(anna, (WELCOME, DESIGN))
    steps.mark_shown(anna, WELCOME)
    old_table = (
        "CREATE TABLE user_setup_steps (user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE"
        " CASCADE, step TEXT NOT NULL CHECK (step IN ('welcome', 'design', 'target', 'token')),"
        " run INTEGER NOT NULL DEFAULT 0, offered_at TEXT NOT NULL, shown_at TEXT,"
        " PRIMARY KEY (user_id, step))"
    )
    with closing(sqlite3.connect(path)) as conn, conn:
        # Zurück auf den Stand vor 133: ohne die Anfragen, die Schritte mit dem alten CHECK.
        rows = conn.execute("SELECT * FROM user_setup_steps ORDER BY step").fetchall()
        conn.execute("DROP TABLE team_requests")
        conn.execute("DROP TABLE user_setup_steps")
        conn.execute(old_table)
        conn.executemany("INSERT INTO user_setup_steps VALUES (?, ?, ?, ?, ?)", rows)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO user_setup_steps VALUES (?, 'team', 1, 'x', NULL)", (anna,))
        undo_ticket_reference(conn)  # 138
        conn.execute("PRAGMA user_version = 132")
        users = conn.execute("SELECT id, username, role FROM users").fetchall()
    assert len(rows) == 2

    Database(path).migrate()

    assert Database(path).schema_version() == latest_schema_version() == len(_MIGRATIONS) >= 133
    assert steps.shown(anna) == {WELCOME}
    assert steps.run(anna) == (WELCOME, DESIGN)
    assert steps.offer(anna, STEPS) == STEPS  # der neue Schritt lässt sich eintragen
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        assert conn.execute("SELECT id, username, role FROM users").fetchall() == users
        assert conn.execute("SELECT COUNT(*) FROM user_app_roles").fetchone()[0] == 1
        columns = [row[1] for row in conn.execute("PRAGMA table_info(team_requests)")]
        assert columns == [
            "id",
            "user_id",
            "team",
            "status",
            "created_at",
            "decided_at",
            "decided_by",
            "reason",
            "seen_at",
        ]
        conn.execute(
            "INSERT INTO team_requests (user_id, team, created_at) VALUES (?, 'Netz', 'x')",
            (anna,),
        )
        with pytest.raises(sqlite3.IntegrityError):  # je Person höchstens eine offene
            conn.execute(
                "INSERT INTO team_requests (user_id, team, created_at) VALUES (?, 'Lager', 'x')",
                (anna,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE team_requests SET status = 'vielleicht'")
        before = conn.execute("SELECT * FROM user_setup_steps ORDER BY step").fetchall()
        # Ein zweiter Lauf (Tests älterer Migrationen spielen sie erneut ab) ändert nichts.
        for statement in _split_statements(_MIGRATIONS[132]):
            conn.execute(statement)
        assert conn.execute("SELECT * FROM user_setup_steps ORDER BY step").fetchall() == before
        assert len(before) == len(STEPS)
        assert conn.execute("SELECT COUNT(*) FROM team_requests").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
