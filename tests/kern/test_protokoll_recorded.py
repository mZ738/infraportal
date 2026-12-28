"""Seit 3.71.0: ``ui.kit.recorded`` schreibt den Eintrag in der Transaktion
der Aktion, über ``Database.before_commit``.

Bis 3.70.x schrieben die Anwendungen ihren Eintrag nach der Aktion in einer eigenen
Transaktion; scheiterte er, war die Aktion wirksam und der Eintrag fehlte.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from infraportal.audit import AUDIT_IP_KEY, AUDIT_RECORDED_KEY, AuditLog, Pending, pending
from infraportal.db import Database
from infraportal.repository import Session
from infraportal.ui.kit import recorded


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    with database.transaction() as conn:
        conn.execute("CREATE TABLE probe (value TEXT NOT NULL)")
    return database


class Notes:
    """Ersatz für ``note`` einer Anwendung: merkt sich die Aufrufe."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, request: Any, session: Session, action: str, target: str = "") -> None:
        self.calls.append((action, target))


def _request() -> Any:
    return SimpleNamespace(scope={"state": {AUDIT_IP_KEY: "192.0.2.7"}}, client=None)


def _session() -> Session:
    return cast(Session, SimpleNamespace(user=SimpleNamespace(username="bea")))


def _entries(database: Database) -> list[tuple[str, str, str, str]]:
    return [(e.actor, e.ip, e.action, e.target) for e in AuditLog(database).entries(limit=10)]


def _probe(database: Database) -> list[str]:
    with database.connect() as conn:
        return [row["value"] for row in conn.execute("SELECT value FROM probe")]


def test_eintrag_in_der_transaktion_der_aktion(database: Database) -> None:
    AuditLog(database)
    notes, request = Notes(), _request()
    with (
        recorded(notes, request, _session(), "Probe löschen", "eins"),
        database.transaction() as conn,
    ):
        conn.execute("INSERT INTO probe VALUES ('eins')")
    assert _probe(database) == ["eins"]
    assert _entries(database) == [("bea", "192.0.2.7", "Probe löschen", "eins")]
    assert notes.calls == []
    assert request.scope["state"][AUDIT_RECORDED_KEY] is True
    assert AuditLog(database).verify().ok


def test_ziel_vor_der_transaktion_gesetzt(database: Database) -> None:
    """Das Ziel zählt so, wie es beim COMMIT der Transaktion steht; danach gesetzt zählt es
    nicht mehr."""
    AuditLog(database)
    with recorded(Notes(), _request(), _session(), "Probe löschen") as entry:
        entry.target = "zwei"
        with database.transaction() as conn:
            conn.execute("INSERT INTO probe VALUES ('zwei')")
        entry.target = "zu spät"
    assert _entries(database) == [("bea", "192.0.2.7", "Probe löschen", "zwei")]


def test_scheitert_die_aktion_fehlt_auch_der_eintrag(database: Database) -> None:
    AuditLog(database)
    notes = Notes()

    def action() -> None:
        with (
            recorded(notes, _request(), _session(), "Probe löschen", "leer"),
            database.transaction() as conn,
        ):
            conn.execute("INSERT INTO probe VALUES ('drei')")
            conn.execute("INSERT INTO probe VALUES (NULL)")

    with pytest.raises(sqlite3.IntegrityError):
        action()
    assert _probe(database) == []
    assert _entries(database) == []
    assert notes.calls == []


def test_scheitert_der_eintrag_scheitert_die_aktion(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    AuditLog(database)

    def broken(*args: object, **kwargs: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("infraportal.audit.write", broken)
    with (
        pytest.raises(sqlite3.OperationalError),
        recorded(Notes(), _request(), _session(), "Probe löschen", "vier"),
        database.transaction() as conn,
    ):
        conn.execute("INSERT INTO probe VALUES ('vier')")
    assert _probe(database) == []


def test_ohne_schreibende_aktion_schreibt_note_danach(database: Database) -> None:
    """Etwa wenn das Ziel schon fehlt: der Eintrag kommt wie bisher über ``note``."""
    AuditLog(database)
    notes, request = Notes(), _request()
    with (
        recorded(notes, request, _session(), "Probe löschen", "fünf"),
        database.connect() as conn,
    ):
        conn.execute("SELECT COUNT(*) FROM probe").fetchone()
    assert notes.calls == [("Probe löschen", "fünf")]
    assert _entries(database) == []
    assert AUDIT_RECORDED_KEY not in request.scope["state"]


def test_ohne_protokoll_an_der_datenbank_schreibt_niemand(tmp_path: Path) -> None:
    """Ohne ``AuditLog`` an dieser Instanz bleibt es beim Weg über ``note``."""
    database = Database(tmp_path / "ohne.sqlite3")
    database.migrate()
    notes = Notes()
    with (
        recorded(notes, _request(), _session(), "Anlegen", "sechs"),
        database.transaction() as conn,
    ):
        conn.execute("CREATE TABLE probe (value TEXT)")
    assert notes.calls == [("Anlegen", "sechs")]
    assert _entries(database) == []


def test_ausstehende_eintraege_ohne_at_commit_schreibt_der_hook_nicht(
    database: Database,
) -> None:
    """Die Kontoaktionen aus 3.70.2 schreiben ihren Eintrag weiter nur ausdrücklich."""
    AuditLog(database)
    entry = Pending("chefin", "", "Rolle ändern", target="bea")
    with pending(entry), database.transaction() as conn:
        conn.execute("INSERT INTO probe VALUES ('sieben')")
    assert not entry.written
    assert _entries(database) == []


def test_der_hook_wird_je_instanz_nur_einmal_angemeldet(database: Database) -> None:
    AuditLog(database)
    AuditLog(database)
    with (
        recorded(Notes(), _request(), _session(), "Probe", "acht"),
        database.transaction() as conn,
    ):
        conn.execute("INSERT INTO probe VALUES ('acht')")
    assert len(_entries(database)) == 1
