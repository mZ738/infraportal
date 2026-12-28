"""Seite Info, Passwort ändern und Backup."""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
import sqlite3
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import __version__, build_info, shared
from infraportal import backup as backup_module
from infraportal.__main__ import main
from infraportal.backup import (
    BackupSettings,
    create_backup,
    newest_backup,
    run_backup,
    run_backup_scheduler,
)
from infraportal.db import Database, latest_schema_version
from infraportal.info import format_uptime
from infraportal.jobs import JOB_BACKUP, last_runs, record_job
from infraportal.repository import Repository

from ..conftest import TEST_PASSWORD, base_env, csrf_from, load_settings_api, login, make_client

NEW_PASSWORD = "ein-ganz-anderes-passwort"


@pytest.fixture
def signed_in(tmp_path: Path) -> Iterator[TestClient]:
    settings = load_settings_api(
        {
            **base_env(tmp_path),
            "API_TOKEN": "t" * 40,
            "AZDO_URL": "https://devops.example.test/Sammlung",
            "AZDO_PAT": "geheimes-pat-das-nie-erscheint",
        }
    )
    with make_client(settings) as client:
        login(client)
        yield client


def change(client: TestClient, current: str, new: str, repeat: str | None = None):
    page = client.get("/account")
    return client.post(
        "/account/password",
        data={
            "csrf_token": csrf_from(page.text),
            "current": current,
            "new": new,
            "repeat": new if repeat is None else repeat,
        },
        follow_redirects=False,
    )


# --- Info ---


def test_info_requires_login(tmp_path: Path) -> None:
    with make_client(load_settings_api(base_env(tmp_path))) as client:
        response = client.get("/info", follow_redirects=False)
    assert response.status_code == 303
    assert "/login" in response.headers["location"]


def test_info_shows_state_but_no_secrets(signed_in: TestClient) -> None:
    page = signed_in.get("/info")
    assert page.status_code == 200
    assert __version__ in page.text
    assert f"{latest_schema_version()} von {latest_schema_version()}" in page.text
    assert "noch nicht gelaufen" in page.text
    assert "geheimes-pat" not in page.text
    assert "t" * 40 not in page.text
    assert "devops.example.test" not in page.text


def test_version_in_footer_only_after_login(tmp_path: Path) -> None:
    with make_client(load_settings_api(base_env(tmp_path))) as client:
        assert __version__ not in client.get("/login").text
        login(client)
        assert f"Version {__version__}" in client.get("/").text
        assert f"Version {__version__}" in client.get("/firewall/").text
        assert f"Version {__version__}" in client.get("/certmanager/").text


def test_healthz_stays_without_version(signed_in: TestClient) -> None:
    assert signed_in.get("/healthz").text == "ok"


def test_build_info_tolerates_missing_or_broken_file(tmp_path: Path) -> None:
    missing = build_info.read_build_info(tmp_path / "fehlt.json")
    assert (missing.commit, missing.date) == (None, None)
    broken = tmp_path / "kaputt.json"
    broken.write_text("[1, 2", encoding="utf-8")
    assert build_info.read_build_info(broken).commit is None
    good = tmp_path / "gut.json"
    good.write_text('{"commit": "0123456789abcdef", "date": "2026-11-06T12:00:00Z"}', "utf-8")
    assert build_info.read_build_info(good) == build_info.BuildInfo(
        "0123456789", "2026-11-06T12:00:00Z"
    )


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(59, "0 Min."), (3700, "1 Std., 1 Min."), (2 * 86400 + 7200, "2 Tage, 2 Std.")],
)
def test_format_uptime(seconds: int, expected: str) -> None:
    assert format_uptime(seconds) == expected


# --- Passwort ---


def test_change_password_keeps_current_session_and_ends_others(tmp_path: Path) -> None:
    settings = load_settings_api(base_env(tmp_path))
    with (
        make_client(settings) as client,
        TestClient(client.app, base_url=str(client.base_url)) as other,
    ):
        login(client)
        login(other)
        response = change(client, TEST_PASSWORD, NEW_PASSWORD)
        assert response.status_code == 303
        assert client.get("/account").status_code == 200
        assert other.get("/account", follow_redirects=False).status_code == 303
    repository = Repository(Database(settings.database_path))
    assert repository.authenticate("admin", NEW_PASSWORD) is not None
    assert repository.authenticate("admin", TEST_PASSWORD) is None


@pytest.mark.parametrize(
    ("current", "new", "repeat", "text"),
    [
        ("falsch-falsch-falsch", NEW_PASSWORD, None, "aktuelle Passwort ist falsch"),
        (TEST_PASSWORD, NEW_PASSWORD, "etwas-anderes-hier", "stimmen nicht"),
        (TEST_PASSWORD, "kurz", None, "mindestens 15"),
        (TEST_PASSWORD, TEST_PASSWORD, None, "unterscheiden"),
    ],
)
def test_change_password_rejected(
    signed_in: TestClient, current: str, new: str, repeat: str | None, text: str
) -> None:
    response = change(signed_in, current, new, repeat)
    assert response.status_code == 400
    assert text in response.text


def test_change_password_needs_csrf(signed_in: TestClient) -> None:
    response = signed_in.post(
        "/account/password",
        data={"current": TEST_PASSWORD, "new": NEW_PASSWORD, "repeat": NEW_PASSWORD},
    )
    assert response.status_code == 403


def test_change_password_throttles_guessing(signed_in: TestClient) -> None:
    for _ in range(5):
        assert change(signed_in, "falsch-falsch-falsch", NEW_PASSWORD).status_code == 400
    assert change(signed_in, TEST_PASSWORD, NEW_PASSWORD).status_code == 429


# --- Backup ---


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db = Database(tmp_path / "portal.sqlite3")
    db.migrate()
    Repository(db).create_user("admin", TEST_PASSWORD)
    return db


def test_backup_can_be_restored(database: Database, tmp_path: Path) -> None:
    source = tmp_path / "portal.sqlite3"
    result = create_backup(source, tmp_path / "backup", keep=3)
    Repository(database).create_user("spaeter", TEST_PASSWORD)
    # Wiederherstellen wie dokumentiert: Datei zurück, WAL und SHM weg.
    restored = tmp_path / "wieder" / "portal.sqlite3"
    restored.parent.mkdir()
    shutil.copy(result.path, restored)
    again = Database(restored)
    again.migrate()
    assert Repository(again).list_users() == ["admin"]


def test_backup_keeps_newest_and_ignores_foreign_files(database: Database, tmp_path: Path) -> None:
    source, target = tmp_path / "portal.sqlite3", tmp_path / "backup"
    target.mkdir()
    foreign = target / "wichtig.sqlite3"
    foreign.write_text("nicht anfassen", encoding="utf-8")
    start = datetime(2026, 11, 1, tzinfo=UTC)
    for day in range(4):
        create_backup(source, target, keep=2, now=start + timedelta(days=day))
    names = sorted(path.name for path in target.iterdir())
    assert names == [
        "portal-20261103-000000.sqlite3",
        "portal-20261104-000000.sqlite3",
        "wichtig.sqlite3",
    ]
    assert newest_backup(target) == start + timedelta(days=3)


def test_failed_backup_leaves_nothing_behind(database: Database, tmp_path: Path) -> None:
    source = tmp_path / "portal.sqlite3"
    settings = BackupSettings(directory=tmp_path / "backup", keep=2)
    first = run_backup(database, source, settings)
    with pytest.raises(ValueError, match="nicht gefunden"):
        run_backup(database, tmp_path / "fehlt.sqlite3", settings)
    assert [path.name for path in settings.directory.iterdir()] == [first.path.name]
    run = last_runs(database)[JOB_BACKUP]
    assert (run.ok, run.summary) == (False, "fehlgeschlagen: ValueError")


def test_backup_rejects_keep_below_one(database: Database, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="mindestens ein"):
        create_backup(tmp_path / "portal.sqlite3", tmp_path / "backup", keep=0)


def test_record_job_overwrites_last_run(database: Database) -> None:
    record_job(database, JOB_BACKUP, ok=False, summary="a")
    record_job(database, JOB_BACKUP, ok=True, summary="b")
    run = last_runs(database)[JOB_BACKUP]
    assert (run.ok, run.summary) == (True, "b")


def test_backup_setting_defaults(tmp_path: Path) -> None:
    # Seit 1.19.0 immer an: ohne BACKUP_DIR neben der Datenbank.
    default = load_settings_api(base_env(tmp_path)).backup
    assert default == BackupSettings(tmp_path / "backup", 14, 24)
    settings = load_settings_api({**base_env(tmp_path), "BACKUP_DIR": str(tmp_path / "b")})
    assert settings.backup == BackupSettings(tmp_path / "b", 14, 24)


def test_backup_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "portal.sqlite3"))
    monkeypatch.delenv("BACKUP_DIR", raising=False)
    assert main(["backup"]) == 0  # Standardordner backup neben der Datenbank
    assert (tmp_path / "backup").is_dir()
    capsys.readouterr()
    assert main(["backup", "--output", str(tmp_path / "b")]) == 0
    assert "geprüft" in capsys.readouterr().out
    copy = next((tmp_path / "b").iterdir())
    with contextlib.closing(sqlite3.connect(copy)) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_backup_command_rejects_keep_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "portal.sqlite3"))
    assert main(["backup", "--output", str(tmp_path / "b"), "--keep", "0"]) == 2
    assert "mindestens ein" in capsys.readouterr().err


def test_scheduler_backs_up_once_while_recent(database: Database, tmp_path: Path) -> None:
    settings = BackupSettings(directory=tmp_path / "backup", keep=2, interval_hours=24)

    async def run() -> None:
        task = asyncio.create_task(
            run_backup_scheduler(database, tmp_path / "portal.sqlite3", settings)
        )
        for _ in range(200):
            await asyncio.sleep(0.01)
            if newest_backup(settings.directory) is not None:
                break
        await asyncio.sleep(0.05)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert len(list(settings.directory.iterdir())) == 1
    assert last_runs(database)[JOB_BACKUP].ok


def test_scheduler_skips_while_another_backup_runs_in_the_process(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nach dem Neuaufbau läuft das Backup der alten Anwendung in seinem Thread weiter; der neue
    Zeitplan startet kein zweites daneben und meldet auch keinen Fehler."""
    monkeypatch.setattr(backup_module, "_BUSY_SECONDS", 0.01)
    settings = BackupSettings(directory=tmp_path / "backup", keep=2, interval_hours=24)
    running = shared.keep(database.path, "backup.lock", threading.Lock)

    async def run() -> None:
        task = asyncio.create_task(
            run_backup_scheduler(database, tmp_path / "portal.sqlite3", settings)
        )
        with running:
            await asyncio.sleep(0.3)
            assert newest_backup(settings.directory) is None
            assert JOB_BACKUP not in last_runs(database)
            assert not task.done()
        for _ in range(200):
            await asyncio.sleep(0.01)
            if newest_backup(settings.directory) is not None:
                break
        await asyncio.sleep(0.05)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert len(list(settings.directory.iterdir())) == 1
    assert last_runs(database)[JOB_BACKUP].ok


def test_cleanup_tolerates_files_another_run_removed(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Räumt ein zweiter Lauf (Kommandozeile neben dem Dienst) dieselben alten Dateien weg, ist
    das kein fehlgeschlagenes Backup."""
    source = tmp_path / "portal.sqlite3"
    settings = BackupSettings(directory=tmp_path / "backup", keep=1)
    start = datetime(2026, 11, 1, tzinfo=UTC)
    old = create_backup(source, settings.directory, keep=1, now=start).path
    orphan = settings.directory / "portal-20261001-000000-git.zip"
    orphan.write_bytes(b"PK")
    found = backup_module._backups
    pattern = backup_module._GIT_NAME

    def backups(directory: Path) -> list[tuple[datetime, Path]]:
        result = found(directory)
        old.unlink(missing_ok=True)  # Der andere Lauf war schneller.
        return result

    class Racing:
        def match(self, name: str) -> object:
            hit = pattern.match(name)
            if hit:
                (settings.directory / name).unlink(missing_ok=True)
            return hit

    monkeypatch.setattr(backup_module, "_backups", backups)
    monkeypatch.setattr(backup_module, "_GIT_NAME", Racing())
    result = run_backup(database, source, settings)
    assert [path.name for path in settings.directory.iterdir()] == [result.path.name]
    assert last_runs(database)[JOB_BACKUP].ok


def test_info_has_tabs(signed_in: TestClient) -> None:
    """Vier Reiter statt vier Kästen untereinander."""
    page = signed_in.get("/info").text
    keys = ["version", "laufzeit", "anbindungen", "laeufe"]
    assert re.findall(r'<a id="tab-([a-z-]+)"', page) == keys
    for key in keys:
        assert f'id="{key}" data-tab-panel' in page
        assert page.count(f'id="{key}"') == 1
    assert 'href="#version" data-tab-selected>Version</a>' in page
    assert page.count("data-tab-selected") == 1
    laeufe = page.split('id="laeufe" data-tab-panel', 1)[1]
    assert "<h2>Letzte Läufe</h2>" in laeufe
    assert "noch nicht gelaufen" in laeufe
    assert "/-/static/tabs.js" in page
