"""Seit 3.70.2: Kontoaktion und Protokolleintrag in einer Transaktion.

Bis 3.70.1 schrieb die Verwaltung den Eintrag erst nach der Aktion in einer eigenen Transaktion;
scheiterte er, war die Aktion wirksam und der Eintrag fehlte, ohne dass die Hash-Kette es zeigte.
"""

from __future__ import annotations

import io
import sqlite3
from pathlib import Path

import pytest

from infraportal import audit
from infraportal.__main__ import main
from infraportal.audit import ACTOR_CLI, AuditLog, Pending, pending
from infraportal.db import Database
from infraportal.monitoring.metrics import MetricSources, collect
from infraportal.repository import ROLE_ADMIN, ROLE_USER, Repository

from ..conftest import base_env

PASSWORD = "ein-langes-passwort-fuer-tests"


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return database


def _actions(database: Database) -> list[tuple[str, str, str, str]]:
    return [
        (e.actor, e.action, e.target, e.outcome)
        for e in reversed(AuditLog(database).entries(limit=50))
    ]


def test_eintrag_entsteht_in_der_transaktion_der_aktion(database: Database) -> None:
    repository = Repository(database)
    repository.create_user("chefin", PASSWORD, ROLE_ADMIN)
    repository.create_user("bea", PASSWORD, ROLE_USER)
    entry = Pending("chefin", "192.0.2.1", "Rolle ändern", target="bea")
    with pending(entry):
        repository.set_role("bea", ROLE_ADMIN)
    assert entry.written
    assert _actions(database) == [("chefin", "Rolle ändern", "bea", "ok")]
    assert AuditLog(database).verify().ok


def test_gescheiterte_aktion_hinterlaesst_keinen_eintrag(database: Database) -> None:
    repository = Repository(database)
    repository.create_user("chefin", PASSWORD, ROLE_ADMIN)
    with (
        pending(Pending("chefin", "", "Rolle ändern", target="chefin")),
        pytest.raises(ValueError, match="letzte Admin"),
    ):
        repository.set_role("chefin", ROLE_USER)
    with (
        pending(Pending("chefin", "", "Benutzer löschen", target="gibtsnicht")),
        pytest.raises(ValueError, match="existiert nicht"),
    ):
        repository.delete_user("gibtsnicht")
    assert _actions(database) == []


def test_scheitert_der_eintrag_scheitert_die_aktion(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ohne Korrektur wäre die Rolle geändert und der Eintrag fehlte."""
    repository = Repository(database)
    repository.create_user("chefin", PASSWORD, ROLE_ADMIN)
    repository.create_user("bea", PASSWORD, ROLE_USER)

    def broken(conn: sqlite3.Connection, *args: object, **kwargs: object) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(audit, "write", broken)
    with (
        pending(Pending("chefin", "", "Rolle ändern", target="bea")),
        pytest.raises(sqlite3.OperationalError),
    ):
        repository.set_role("bea", ROLE_ADMIN)
    assert repository.user_rows()[0].role == ROLE_USER  # bea, alphabetisch zuerst


def test_ohne_ausstehenden_eintrag_bleibt_alles_wie_bisher(database: Database) -> None:
    repository = Repository(database)
    repository.create_user("chefin", PASSWORD, ROLE_ADMIN)
    assert _actions(database) == []


def test_verlorene_eintraege_werden_gezaehlt(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = audit.lost_entries()

    def broken(conn: sqlite3.Connection, *args: object, **kwargs: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(audit, "write", broken)
    AuditLog(database).record("chefin", "", "Einstellung ändern")
    assert audit.lost_entries() == before + 1
    text = collect(MetricSources(), audit.utc_now())
    assert f"portal_audit_entries_lost {before + 1}" in text


@pytest.fixture
def portal_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("LOG_FILE", "PORTAL_ENV_FILE", "LOG_LEVEL"):
        monkeypatch.delenv(key, raising=False)
    env = base_env(tmp_path)
    del env["BOOTSTRAP_ADMIN_USERNAME"], env["BOOTSTRAP_ADMIN_PASSWORD"]
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return Path(env["DATABASE_PATH"])


def test_kommandozeile_schreibt_ins_protokoll(
    portal_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bis 3.70.1 standen Konto-Befehle der Kommandozeile nicht im Änderungsprotokoll."""
    monkeypatch.setattr("getpass.getuser", lambda: "betrieb")
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    assert main(["create-user", "ops", "--password-stdin"]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    assert main(["create-user", "bea", "--password-stdin", "--role", "user"]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "-neu\n"))
    assert main(["set-password", "bea", "--password-stdin"]) == 0
    assert main(["set-role", "bea", "viewer"]) == 0
    assert main(["delete-user", "bea"]) == 0
    assert main(["delete-user", "bea"]) == 2
    database = Database(portal_env)
    actor = f"{ACTOR_CLI} (betrieb)"
    assert _actions(database) == [
        (actor, "Benutzer anlegen", "ops", "ok"),
        (actor, "Benutzer anlegen", "bea", "ok"),
        (actor, "Passwort setzen", "bea", "ok"),
        (actor, "Rolle ändern", "bea: viewer", "ok"),
        (actor, "Benutzer löschen", "bea", "ok"),
    ]
    assert AuditLog(database).verify().ok
