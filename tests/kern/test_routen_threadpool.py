"""Sechs schreibende Routen arbeiten nicht im Event-Loop.

Die Routen sind ``async def``, weil sie das Formular selbst lesen. Bis 3.70.x lasen und
schrieben sie danach direkt im Event-Loop; solange wartete jede andere Anfrage. Geprüft wird an
der einen Stelle, an der jede Verbindung zur Datenbank entsteht: Kommt der Aufruf aus einer der
drei Dateien, darf dort keine Event-Loop laufen.
"""

from __future__ import annotations

import asyncio
import sqlite3
import traceback
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.monitoring.pushchecks import PushCheckRepository
from infraportal.web import create_app

from ..adwatch.test_ad_waechter import FakeDirectory, change_once, checked
from ..conftest import base_env, csrf_from, load_settings_api, login
from ..sap.test_sap import report

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ROUTE_FILES = ("adwatch/web/groups.py", "monitoring/web/pushchecks.py", "sap/web/systems.py")
LOOP = "loop"
THREAD = "thread"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings_api(
        {
            **base_env(tmp_path),
            "API_TOKEN": TOKEN,
            "ADWATCH_GROUPS": "firma.test\\Gruppe-Admins\nfirma.test\\Gruppe-Backup",
        }
    )


@pytest.fixture
def fake() -> FakeDirectory:
    return FakeDirectory()


@pytest.fixture
def client(settings: Settings, fake: FakeDirectory) -> Iterator[TestClient]:
    app = create_app(settings, start_scheduler=False, directory=fake)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        yield test_client


@contextmanager
def connections(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, str]]]:
    """Sammelt je Verbindung, die eine der drei Dateien öffnet, wo sie entsteht.

    Im Threadpool läuft keine Loop (``get_running_loop`` wirft). Anmeldung und Middleware
    zählen nicht: nur Aufrufe, in deren Aufrufkette eine der Dateien steht."""
    found: list[tuple[str, str]] = []
    original = Database._connect

    def spy(self: Database, *, scoped: str = "") -> sqlite3.Connection:
        chain = [
            f"{name}:{frame.name}"
            for frame in traceback.extract_stack()
            for name in [Path(frame.filename).as_posix().rpartition("/infraportal/")[2]]
            if name in ROUTE_FILES
        ]
        if chain:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                where = THREAD
            else:
                where = LOOP
            found.append((where, f"{scoped}: {' > '.join(chain)}"))
        return original(self, scoped=scoped)

    with monkeypatch.context() as patch:
        patch.setattr(Database, "_connect", spy)
        yield found


def only_threads(found: list[tuple[str, str]]) -> None:
    """Die Route hat die Datenbank benutzt, und nie im Event-Loop."""
    assert found
    assert [chain for where, chain in found if where == LOOP] == []


def audit(settings: Settings, like: str) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, target FROM audit_log WHERE action LIKE ? ORDER BY id", (like,)
        ).fetchall()


def test_adwatch_clear_runs_in_the_threadpool(
    client: TestClient, settings: Settings, fake: FakeDirectory, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = change_once(client, fake)
    group = {"csrf_token": token, "domain": "firma.test", "group": "GRUPPE-ADMINS"}
    with connections(monkeypatch) as found:
        cleared = client.post(
            "/adwatch/geklaert", data={**group, "reason": "Auftrag 4711"}, follow_redirects=False
        )
        again = client.post(
            "/adwatch/geklaert", data={**group, "reason": ""}, follow_redirects=False
        )
        reopened = client.post(
            "/adwatch/geklaert", data={**group, "reopen": "1"}, follow_redirects=False
        )
        unknown = client.post(
            "/adwatch/geklaert", data={**group, "group": "Gruppe-Fremd", "reason": ""}
        )
    assert (cleared.status_code, cleared.headers["location"]) == (303, "/adwatch/?msg=cleared")
    assert (again.status_code, again.headers["location"]) == (303, "/adwatch/?msg=nothing")
    assert (reopened.status_code, reopened.headers["location"]) == (303, "/adwatch/?msg=reopened")
    assert unknown.status_code == 404
    only_threads(found)
    entries = audit(settings, "AD-Gruppe: Änderungen%")
    assert [action for action, _ in entries] == [
        "AD-Gruppe: Änderungen als geklärt markieren",
        "AD-Gruppe: Änderungen wieder öffnen",
    ]
    assert entries[0][1].startswith("GRUPPE-ADMINS@firma.test, bis ")
    assert entries[1][1] == "GRUPPE-ADMINS@firma.test"


def test_adwatch_set_team_runs_in_the_threadpool(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = checked(client)
    with connections(monkeypatch) as found:
        refused = client.post("/adwatch/gruppen/1/team", data={"csrf_token": token, "team": ""})
        missing = client.post(
            "/adwatch/gruppen/99/team", data={"csrf_token": token, "team": "Betrieb"}
        )
        saved = client.post(
            "/adwatch/gruppen/1/team",
            data={"csrf_token": token, "team": " Betrieb "},
            follow_redirects=False,
        )
    assert refused.status_code == 400
    assert "Bitte das Sachgebiet angeben." in refused.text
    assert missing.status_code == 404
    assert (saved.status_code, saved.headers["location"]) == (
        303,
        "/adwatch/gruppen/1?msg=team_saved",
    )
    only_threads(found)
    assert audit(settings, "AD-Gruppe: Sachgebiet setzen") == [
        ("AD-Gruppe: Sachgebiet setzen", "GRUPPE-ADMINS@firma.test: Betrieb")
    ]


def push_check(client: TestClient, settings: Settings) -> tuple[int, str]:
    """Eine gemeldete Prüfung; liefert ihre Nummer und das CSRF-Token der Sitzung."""
    body = {
        "collector": "verwaltung01.firma.example",
        "checks": [{"name": "Lauf Mandant 1", "status": "ok"}],
    }
    assert client.post("/api/v1/monitoring/checks", json=body, headers=AUTH).status_code == 200
    (check,) = PushCheckRepository(Database(settings.database_path)).all()
    assert login(client).status_code == 303
    return check.id, csrf_from(client.get(f"/monitoring/push/{check.id}").text)


def test_push_team_runs_in_the_threadpool(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    check_id, token = push_check(client, settings)
    path = f"/monitoring/push/{check_id}/team"
    with connections(monkeypatch) as found:
        refused = client.post(path, data={"csrf_token": token, "team": " "})
        missing = client.post(
            "/monitoring/push/999/team", data={"csrf_token": token, "team": "Betrieb"}
        )
        saved = client.post(
            path, data={"csrf_token": token, "team": "Betrieb"}, follow_redirects=False
        )
    assert refused.status_code == 400
    assert "Bitte das Sachgebiet angeben." in refused.text
    assert missing.status_code == 404
    assert (saved.status_code, saved.headers["location"]) == (
        303,
        f"/monitoring/push/{check_id}?msg=team_saved",
    )
    only_threads(found)
    assert audit(settings, "Gemeldete Prüfung%") == [
        ("Gemeldete Prüfung: Sachgebiet setzen", "Lauf Mandant 1: Betrieb")
    ]


def test_push_delete_runs_in_the_threadpool(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    check_id, token = push_check(client, settings)
    path = f"/monitoring/push/{check_id}/delete"
    with connections(monkeypatch) as found:
        gone = client.post(path, data={"csrf_token": token}, follow_redirects=False)
        missing = client.post(path, data={"csrf_token": token})
    assert (gone.status_code, gone.headers["location"]) == (
        303,
        "/monitoring/push?msg=push_deleted",
    )
    assert missing.status_code == 404
    only_threads(found)
    assert PushCheckRepository(Database(settings.database_path)).all() == []
    assert audit(settings, "Gemeldete Prüfung%") == [
        ("Gemeldete Prüfung löschen", "Lauf Mandant 1")
    ]


def sap_system(client: TestClient) -> str:
    """Ein gemeldetes SAP-System H01; liefert das CSRF-Token der Sitzung."""
    assert client.post("/api/v1/sap/report", json=report(), headers=AUTH).status_code == 200
    assert login(client).status_code == 303
    return csrf_from(client.get("/sap/systems/H01").text)


def test_sap_system_edit_runs_in_the_threadpool(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = sap_system(client)
    data = {"csrf_token": token, "description": "ERP", "environment": "Test", "team": "Team A"}
    with connections(monkeypatch) as found:
        refused = client.post("/sap/systems/H01/edit", data={**data, "team": ""})
        missing = client.post("/sap/systems/X99/edit", data=data)
        saved = client.post("/sap/systems/H01/edit", data=data, follow_redirects=False)
    assert refused.status_code == 400
    assert "Bitte das Sachgebiet angeben." in refused.text
    assert missing.status_code == 404
    assert (saved.status_code, saved.headers["location"]) == (303, "/sap/systems/H01?msg=saved")
    only_threads(found)
    assert audit(settings, "SAP-System%") == [("SAP-System ändern", "H01")]


def test_sap_system_delete_runs_in_the_threadpool(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = sap_system(client)
    with connections(monkeypatch) as found:
        gone = client.post(
            "/sap/systems/H01/delete", data={"csrf_token": token}, follow_redirects=False
        )
        missing = client.post("/sap/systems/H01/delete", data={"csrf_token": token})
    assert (gone.status_code, gone.headers["location"]) == (303, "/sap/?msg=deleted")
    assert missing.status_code == 404
    only_threads(found)
    assert audit(settings, "SAP-System%") == [("SAP-System entfernen", "H01")]
