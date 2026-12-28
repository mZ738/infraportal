"""Seit 4.7.0: „Starten“ achtet auf das Sachgebiet des Objekts.

Bis 4.6.0 prüften Liste, Bestätigungsseite und Start nur die Freigabeliste. Ein auf Sachgebiete
Eingeschränkter mit Schreibrecht startete so auch Objekte fremder Sachgebiete, obwohl er deren
Läufe nicht sah. Das Sachgebiet kommt wie bei den Läufen aus ``AUTOMIC_TEAM_RULES``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.db import Database
from infraportal.repository import ROLE_USER, Repository

from ..conftest import csrf_from, load_settings_api, login, make_client
from .test_web import OTHER, audit, env, fake_of

OWN = "JOBS.TEAMA.TAEGLICH"
FOREIGN = "JOBS.NETZ.TAEGLICH"
NO_TEAM = "JOBP.OHNE.REGEL"


@pytest.fixture
def portal(tmp_path: Path):
    settings = load_settings_api(
        env(
            tmp_path,
            AUTOMIC_STARTABLE=f"{OWN}\n{FOREIGN}\n{NO_TEAM}",
            AUTOMIC_TEAM_RULES="JOBS.TEAMA.* = Team A\nJOBS.NETZ.* = Netz",
        )
    )
    with make_client(settings) as client:
        yield client, settings


def as_user(client: TestClient, settings, teams: tuple[str, ...] | None) -> str:
    database = Database(settings.database_path)
    database.migrate()
    repository = Repository(database)
    repository.create_user("schreibt", OTHER, ROLE_USER, apps=["automic"])
    repository.set_teams("schreibt", teams, restricted=True)
    assert login(client, "schreibt", OTHER).status_code == 303
    return csrf_from(client.get("/account").text)


def start(client: TestClient, token: str, name: str):
    data = {"csrf_token": token, "name": name, "confirm": "1"}
    return client.post("/automic/start", data=data, follow_redirects=False)


def test_restricted_user_sees_and_starts_only_own_objects(portal) -> None:
    client, settings = portal
    token = as_user(client, settings, ("team a",))  # Groß-/Kleinschreibung egal
    fake = fake_of(client)
    page = client.get("/automic/start").text
    assert OWN in page
    assert FOREIGN not in page
    assert NO_TEAM not in page  # ohne Regel kein Sachgebiet: verborgen wie überall
    assert client.get(f"/automic/start?name={OWN}").status_code == 200
    for hidden in (FOREIGN, NO_TEAM):
        assert client.get(f"/automic/start?name={hidden}").status_code == 404, hidden
        denied = start(client, token, hidden)
        assert denied.status_code == 303, hidden
        assert denied.headers["location"].endswith("msg=not_startable"), hidden
    assert fake.requests == []

    started = start(client, token, OWN)
    assert started.status_code == 200
    assert f"{OWN} gestartet, Lauf 9001" in started.text
    assert FOREIGN not in started.text  # auch die Liste unter der Meldung ist gefiltert
    assert len(fake.requests) == 1
    assert audit(settings) == [
        ("Automic-Objekt starten", FOREIGN, "nicht freigegeben"),
        ("Automic-Objekt starten", NO_TEAM, "nicht freigegeben"),
        ("Automic-Objekt starten", f"{OWN} (Lauf 9001)", "gestartet"),
    ]


def test_restricted_user_without_matching_objects_gets_a_hint(portal) -> None:
    client, settings = portal
    as_user(client, settings, ("Andere",))
    page = client.get("/automic/start").text
    assert "kein Objekt Ihrer Sachgebiete" in page
    assert "Die Freigabeliste ist leer" not in page
    for name in (OWN, FOREIGN, NO_TEAM):
        assert name not in page


def test_unrestricted_user_starts_everything(portal) -> None:
    client, settings = portal
    token = as_user(client, settings, None)
    fake = fake_of(client)
    page = client.get("/automic/start").text
    for name in (OWN, FOREIGN, NO_TEAM):
        assert name in page
        assert client.get(f"/automic/start?name={name}").status_code == 200, name
        assert start(client, token, name).status_code == 200, name
    assert len(fake.requests) == 3


def test_membership_without_restriction_changes_nothing(portal) -> None:
    """Zugehörigkeit allein schränkt nicht ein (seit 3.48.0)."""
    client, settings = portal
    database = Database(settings.database_path)
    database.migrate()
    repository = Repository(database)
    repository.create_user("schreibt", OTHER, ROLE_USER, apps=["automic"])
    repository.set_teams("schreibt", ("Team A",), restricted=False)
    assert login(client, "schreibt", OTHER).status_code == 303
    assert FOREIGN in client.get("/automic/start").text
    assert client.get(f"/automic/start?name={FOREIGN}").status_code == 200


def test_admin_is_never_restricted(portal) -> None:
    client, settings = portal
    database = Database(settings.database_path)
    Repository(database).set_teams("admin", ("Team A",), restricted=True)
    assert login(client).status_code == 303
    page = client.get("/automic/start").text
    for name in (OWN, FOREIGN, NO_TEAM):
        assert name in page
    assert client.get(f"/automic/start?name={FOREIGN}").status_code == 200
