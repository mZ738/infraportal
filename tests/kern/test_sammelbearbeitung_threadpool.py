"""Sammelbearbeitung: Nach dem Lesen des Formulars läuft nichts Blockierendes in der Event-Loop.

Die Routen sind ``async def``, weil sie das Formular selbst lesen. Listen lesen, Vorschau
rechnen, Seite rendern, schreiben und protokollieren gehören in den Threadpool; sonst warten
solange alle anderen Anfragen. Geprüft wird an der einen Stelle, an der jede Verbindung zur
Datenbank entsteht: Dort darf während der Anfrage keine Event-Loop laufen.
"""

from __future__ import annotations

import asyncio
import sqlite3
import traceback
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.software.repository import SoftwareRepository

from ..conftest import csrf_from, login

ROUTES = (
    "/certmanager/bulk",
    "/firewall/servers/bulk",
    "/firewall/rules/bulk",
    "/licenses/licenses/bulk",
    "/licenses/pools/bulk",
    "/licenses/credentials/bulk",
    "/software/bulk",
    "/systems/bulk",
    "/tasks/list/bulk",
)
BULK_FILES = ("bulkedit.py", "bulk.py", "teamlist.py")


@contextmanager
def connections_in_loop(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Sammelt Verbindungen, die die Sammelbearbeitung im Thread der Event-Loop öffnet.

    Im Threadpool läuft keine Loop (``get_running_loop`` wirft). Anmeldung und Middleware
    zählen nicht: nur Aufrufe, in deren Aufrufkette eine Datei der Sammelbearbeitung steht."""
    found: list[str] = []
    original = Database._connect

    def spy(self: Database, *, scoped: str) -> sqlite3.Connection:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return original(self, scoped=scoped)
        chain = [
            f"{Path(frame.filename).parent.name}/{Path(frame.filename).name}:{frame.name}"
            for frame in traceback.extract_stack()
            if Path(frame.filename).name in BULK_FILES
        ]
        if chain:
            found.append(f"{scoped}: {' > '.join(chain)}")
        return original(self, scoped=scoped)

    with monkeypatch.context() as patch:
        patch.setattr(Database, "_connect", spy)
        yield found


@pytest.mark.parametrize("route", ROUTES)
def test_bulk_preview_reads_outside_the_event_loop(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    login(client)
    form = {"csrf_token": csrf_from(client.get("/").text), "all": "1", "field": "team"}
    with connections_in_loop(monkeypatch) as found:
        response = client.post(route, data=form, follow_redirects=False)
    # Leere Liste: Die Treffer werden gelesen, dann kommt die Seite mit der Meldung.
    assert response.status_code == 400, response.text[:500]
    assert "Keine Einträge ausgewählt" in response.text
    assert found == []


def test_bulk_write_and_audit_run_outside_the_event_loop(
    client: TestClient, settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = SoftwareRepository(Database(settings.database_path))
    product = repository.add_product(
        "PuTTY", str(tmp_path / "putty"), now=datetime(2026, 12, 1, tzinfo=UTC), team="Betrieb"
    )
    login(client)
    form = {
        "csrf_token": csrf_from(client.get("/").text),
        "id": str(product),
        "field": "team",
        "value": "Netz",
    }
    with connections_in_loop(monkeypatch) as found:
        preview = client.post("/software/bulk", data=form)
        assert preview.status_code == 200, preview.text[:500]
        signature = preview.text.split('name="signature" value="')[1].split('"')[0]
        done = client.post(
            "/software/bulk",
            data={**form, "step": "apply", "signature": signature},
            follow_redirects=False,
        )
    assert done.headers["location"] == "/software/?msg=bulk_saved"
    assert found == []
    # Geschrieben und protokolliert wie bisher: ein Eintrag je Sammeländerung.
    changed = repository.get_product(product)
    assert changed is not None
    assert changed.team == "Netz"
    with closing(sqlite3.connect(settings.database_path)) as conn:
        audit = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Software: Sammeländerung'"
        ).fetchall()
    assert audit == [("Sachgebiet: Netz (1): PuTTY",)]
