"""SQLite-Befunde zur Stabilität."""

from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import AbstractContextManager
from pathlib import Path

import pytest

from infraportal import db
from infraportal.audit import AuditLog, note_version, remember_previous_version
from infraportal.db import Database
from infraportal.repository import Repository

SID_ALICE = "S-1-5-21-1-2-3-1101"
SID_BOB = "S-1-5-21-1-2-3-1102"
PASSWORD = "ein-langes-lokales-passwort"


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return database


# --- S3: ROLLBACK nur bei offener Transaktion ------------------------------------------------


def _rolled_back_by_sqlite(connection: sqlite3.Connection) -> None:
    """So steht die Verbindung nach SQLITE_FULL oder SQLITE_IOERR da: Transaktion schon weg."""
    connection.execute("ROLLBACK")


def _fail_inside(context: AbstractContextManager[sqlite3.Connection], error: Exception) -> None:
    with context as conn:
        _rolled_back_by_sqlite(conn)
        raise error


def test_transaction_keeps_the_original_error(database: Database) -> None:
    with pytest.raises(ValueError, match="eigentlicher Fehler"):
        _fail_inside(database.transaction(), ValueError("eigentlicher Fehler"))
    with pytest.raises(sqlite3.IntegrityError, match="eigentlicher Fehler"):
        _fail_inside(database.transaction(), sqlite3.IntegrityError("eigentlicher Fehler"))


def test_read_snapshot_keeps_the_original_error(database: Database) -> None:
    with pytest.raises(ValueError, match="eigentlicher Fehler"):
        _fail_inside(database.read_snapshot(), ValueError("eigentlicher Fehler"))


def test_migration_keeps_the_original_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_step(connection: sqlite3.Connection) -> None:
        _rolled_back_by_sqlite(connection)
        raise ValueError("eigentlicher Fehler")

    monkeypatch.setitem(db._STEPS, 1, failing_step)
    database = Database(tmp_path / "neu.sqlite3")
    with pytest.raises(ValueError, match="eigentlicher Fehler"):
        database.migrate()
    assert database.schema_version() == 0


def test_seal_keeps_the_original_error(database: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_seal(connection: sqlite3.Connection) -> None:
        _rolled_back_by_sqlite(connection)
        raise ValueError("eigentlicher Fehler")

    monkeypatch.setattr(db.auditchain, "seal", failing_seal)
    with pytest.raises(ValueError, match="eigentlicher Fehler"):
        database.migrate()


# --- S4/S5: AD-Anmeldung ---------------------------------------------------------------------


def _write_lock_free(path: Path) -> bool:
    """True, wenn gerade keine Verbindung die Schreibsperre hält."""
    probe = sqlite3.connect(path, timeout=0, isolation_level=None)
    try:
        probe.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError:
        return False
    else:
        probe.execute("ROLLBACK")
        return True
    finally:
        probe.close()


def test_password_hash_outside_the_write_lock(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S4: Verknüpfung über den Namen ersetzt das Portal-Passwort; scrypt läuft vor der Sperre."""
    from infraportal import repository

    r = Repository(database)
    r.create_user("bob", PASSWORD, "user")
    with database.transaction() as conn:
        conn.execute("UPDATE users SET ad_account = 'bob' WHERE username = 'bob'")
    real_hash = repository.hash_password
    lock_free: list[bool] = []

    def watching_hash(password: str) -> str:
        lock_free.append(_write_lock_free(database.path))
        return real_hash(password)

    monkeypatch.setattr(repository, "hash_password", watching_hash)
    user, how = r.user_for_ad(SID_BOB, "bob", "firma.test", link_by_name=True)
    assert (user.username, how) == ("bob", "verknüpft")
    user, how = r.user_for_ad(SID_ALICE, "alice", "firma.test", link_by_name=True)
    assert (user.username, how) == ("alice", "angelegt")
    # Ein Hash je Anmeldung: Die Erstanlage nimmt den vorab berechneten.
    assert lock_free == [True, True]


def test_first_login_survives_a_concurrent_user_with_the_same_name(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S5: Legt jemand anderes gleichzeitig „alice“ an, wählt die Erstanlage den nächsten
    freien Namen. Früher lag die Namenssuche vor der Sperre, und die Anmeldung
    scheiterte mit „Kein Benutzer für das AD-Konto“."""
    from infraportal import repository

    r = Repository(database)
    real_hash = repository.hash_password
    raced: list[str] = []

    def racing_hash(password: str) -> str:
        if not raced:
            raced.append("alice")
            Repository(database).create_user("alice", PASSWORD, "user")
        return real_hash(password)

    monkeypatch.setattr(repository, "hash_password", racing_hash)
    user, how = r.user_for_ad(SID_ALICE, "alice", "firma.test")
    assert raced == ["alice"]
    assert (user.username, how) == ("alice@firma.test", "angelegt")
    assert sorted(r.list_users()) == ["alice", "alice@firma.test"]


# --- S7: Versionswechsel nur einmal protokolliert --------------------------------------------


def test_concurrent_start_notes_the_version_once(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prozess A hält zwischen Lesen und Schreiben an; B startet derweil mit derselben Version.

    Früher las B die alte Version ohne Sperre und protokollierte den Wechsel ein
    zweites Mal; jetzt wartet B auf A und sieht die neue Version.
    """
    from infraportal import audit

    remember_previous_version(database, "1.0.0")
    real_now = audit.utc_now
    results: dict[str, str | None] = {}
    other = threading.Thread(target=lambda: results.update(b=note_version(database, "2.0.0")))
    paused: list[bool] = []

    def pausing_now():
        if not paused:
            paused.append(True)
            other.start()
            other.join(timeout=1.0)
        return real_now()

    monkeypatch.setattr(audit, "utc_now", pausing_now)
    results["a"] = note_version(database, "2.0.0")
    other.join(timeout=15.0)
    assert not other.is_alive()
    assert results == {"a": "Update 1.0.0 → 2.0.0", "b": None}
    updates = [e for e in AuditLog(database).entries() if e.action == "Update"]
    assert [e.target for e in updates] == ["1.0.0 → 2.0.0"]


# --- S11: synchronous = FULL ausdrücklich ----------------------------------------------------


def test_connections_write_with_synchronous_full(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Auch wenn SQLite anders übersetzt ist (hier: OFF als Vorgabe), gilt FULL (= 2)."""
    real_connect = sqlite3.connect

    def connect_with_other_default(*args, **kwargs):
        connection = real_connect(*args, **kwargs)
        connection.execute("PRAGMA synchronous = OFF")
        return connection

    monkeypatch.setattr(db.sqlite3, "connect", connect_with_other_default)
    with database.connect() as conn:
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2
    with database.transaction() as conn:
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2


# --- S12: Warnung ohne WAL -------------------------------------------------------------------


def test_warns_when_wal_is_not_available(caplog: pytest.LogCaptureFixture) -> None:
    """Eine Datenbank im Speicher kennt kein WAL; SQLite meldet dann ``memory``."""
    with caplog.at_level(logging.WARNING, logger="infraportal.db"):
        Database(Path(":memory:")).migrate()
    assert any("WAL nicht aktiv" in r.getMessage() for r in caplog.records)


def test_no_warning_with_wal(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="infraportal.db"):
        Database(tmp_path / "portal.sqlite3").migrate()
    assert not any("WAL nicht aktiv" in r.getMessage() for r in caplog.records)
