"""Anlegen, Ändern und Löschen laufen nach dem Formular im Threadpool.

Die sechs Routen für Lizenzen und Zugänge sind ``async def``, weil sie das Formular selbst lesen.
Alles danach (Pools und Server nachschlagen, Formular prüfen, speichern, löschen, protokollieren)
gehört in den Threadpool; sonst warten solange alle anderen Anfragen. Geprüft wird wie in
``tests/kern/test_sammelbearbeitung_threadpool.py`` an der Stelle, an der jede Verbindung zur
Datenbank entsteht: Steht ein Modul der Oberfläche in der Aufrufkette, darf dort keine Event-Loop
laufen. Anmeldung und Middleware zählen nicht.
"""

from __future__ import annotations

import asyncio
import sqlite3
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import audit
from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.licenses.repository import LicenseRepository

from ..conftest import base_env, csrf_from, login, make_client


def _in_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False  # im Threadpool läuft keine Loop
    return True


def _ui_frame(filename: str) -> bool:
    path = Path(filename)
    return path.parent.name == "web" and path.parent.parent.name == "licenses"


@contextmanager
def watched(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[list[str], list[tuple[str, bool]]]]:
    """Verbindungen, die die Oberfläche im Thread der Event-Loop öffnet, und je Eintrag im
    Änderungsprotokoll die Aktion und ob er im Thread der Event-Loop geschrieben wurde."""
    connections: list[str] = []
    entries: list[tuple[str, bool]] = []
    connect = Database._connect
    write = audit.write

    def spy_connect(self: Database, *, scoped: str = "") -> sqlite3.Connection:
        if _in_loop():
            chain = [
                f"{Path(frame.filename).name}:{frame.name}"
                for frame in traceback.extract_stack()
                if _ui_frame(frame.filename)
            ]
            if chain:
                connections.append(f"{scoped}: {' > '.join(chain)}")
        return connect(self, scoped=scoped)

    # ``audit.write`` läuft je Eintrag genau einmal, im Rückfallweg über ``AuditLog.record``
    # ebenso wie in der Transaktion der Aktion (``ui.kit.recorded``).
    def spy_write(conn: sqlite3.Connection, actor: str, ip: str, action: str, **more: str) -> None:
        entries.append((action, _in_loop()))
        write(conn, actor, ip, action, **more)

    with monkeypatch.context() as patch:
        patch.setattr(Database, "_connect", spy_connect)
        patch.setattr(audit, "write", spy_write)
        yield connections, entries


@pytest.fixture
def setup(tmp_path: Path) -> Iterator[tuple[TestClient, LicenseRepository]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        assert login(client).status_code == 303
        yield client, LicenseRepository(Database(settings.database_path))


def _token(client: TestClient) -> str:
    return csrf_from(client.get("/account").text)


def _license(client: TestClient, **fields: str) -> dict[str, str]:
    """Alle Felder des Formulars, wie der Browser sie schickt."""
    return {
        "csrf_token": _token(client),
        "product": "Editor Pro",
        "vendor": "Beispiel GmbH",
        "kind": "subscription",
        "purchased": "10",
        "used": "4",
        "starts_on": "2026-01-01",
        "ends_on": "2027-01-01",
        "contract": "V-123",
        "notice": "3 Monate",
        "responsible": "Team Arbeitsplatz",
        "note": "",
        "warn_days": "",
        "critical_days": "",
        "systems": "",
        "pool": "",
        "team": "Betrieb",
        "tenants": "",
        "license_number": "",
    } | fields


def _credential(client: TestClient, **fields: str) -> dict[str, str]:
    """Alle Felder des Formulars, wie der Browser sie schickt."""
    return {
        "csrf_token": _token(client),
        "name": "Token Backup",
        "kind": "apikey",
        "service": "Backup",
        "owner": "Ops",
        "expires_on": "2027-06-30",
        "note": "",
        "warn_days": "",
        "critical_days": "",
        "systems": "",
        "team": "Betrieb",
    } | fields


def _new_license(client: TestClient, repository: LicenseRepository) -> int:
    answer = client.post("/licenses/licenses/new", data=_license(client), follow_redirects=False)
    assert answer.status_code == 303, answer.text[:500]
    return repository.licenses()[0].id


def _new_credential(client: TestClient, repository: LicenseRepository) -> int:
    answer = client.post(
        "/licenses/credentials/new", data=_credential(client), follow_redirects=False
    )
    assert answer.status_code == 303, answer.text[:500]
    return repository.credentials()[0].id


Prepare = Callable[[TestClient, LicenseRepository], tuple[str, dict[str, str]]]


def license_create(client: TestClient, repository: LicenseRepository) -> tuple[str, dict[str, str]]:
    return "/licenses/licenses/new", _license(client)


def license_update(client: TestClient, repository: LicenseRepository) -> tuple[str, dict[str, str]]:
    number = _new_license(client, repository)
    return f"/licenses/licenses/{number}", _license(client, used="7")


def license_delete(client: TestClient, repository: LicenseRepository) -> tuple[str, dict[str, str]]:
    number = _new_license(client, repository)
    return f"/licenses/licenses/{number}/delete", {"csrf_token": _token(client)}


def credential_create(
    client: TestClient, repository: LicenseRepository
) -> tuple[str, dict[str, str]]:
    return "/licenses/credentials/new", _credential(client)


def credential_update(
    client: TestClient, repository: LicenseRepository
) -> tuple[str, dict[str, str]]:
    number = _new_credential(client, repository)
    return f"/licenses/credentials/{number}", _credential(client, owner="Betrieb")


def credential_delete(
    client: TestClient, repository: LicenseRepository
) -> tuple[str, dict[str, str]]:
    number = _new_credential(client, repository)
    return f"/licenses/credentials/{number}/delete", {"csrf_token": _token(client)}


@pytest.mark.parametrize(
    ("prepare", "action", "location"),
    [
        (license_create, "Lizenz anlegen", "/licenses/licenses?msg=saved"),
        (license_update, "Lizenz ändern", "/licenses/licenses?msg=saved"),
        (license_delete, "Lizenz löschen", "/licenses/licenses?msg=deleted"),
        (credential_create, "Zugang anlegen", "/licenses/credentials?msg=saved"),
        (credential_update, "Zugang ändern", "/licenses/credentials?msg=saved"),
        (credential_delete, "Zugang löschen", "/licenses/credentials?msg=deleted"),
    ],
    ids=[
        "license_create",
        "license_update",
        "license_delete",
        "credential_create",
        "credential_update",
        "credential_delete",
    ],
)
def test_route_works_outside_the_event_loop(
    setup: tuple[TestClient, LicenseRepository],
    monkeypatch: pytest.MonkeyPatch,
    prepare: Prepare,
    action: str,
    location: str,
) -> None:
    client, repository = setup
    path, data = prepare(client, repository)
    with watched(monkeypatch) as (connections, entries):
        answer = client.post(path, data=data, follow_redirects=False)
    assert answer.status_code == 303, answer.text[:500]
    assert answer.headers["location"] == location
    assert connections == []
    # Der Eintrag im Änderungsprotokoll kommt wie bisher genau einmal, ebenfalls im Threadpool.
    assert [in_loop for name, in_loop in entries if name == action] == [False]


def test_form_errors_are_rendered_outside_the_event_loop(
    setup: tuple[TestClient, LicenseRepository], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Auch das Formular mit Feldfehlern (Server und Pools nachschlagen) entsteht im Threadpool."""
    client, _ = setup
    data = _license(client, product="", systems="gibtsnicht")
    with watched(monkeypatch) as (connections, entries):
        answer = client.post("/licenses/licenses/new", data=data, follow_redirects=False)
    assert answer.status_code == 400
    assert "nicht im Inventar: gibtsnicht" in answer.text
    assert connections == []
    assert not [name for name, _ in entries if name.startswith("Lizenz")]
