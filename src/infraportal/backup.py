"""Backup der SQLite-Datei im laufenden Betrieb, geprüft und mit begrenzter Aufbewahrung.

Seit 3.53.0 gehört dazu ein ZIP der Repositories der Anwendung Git, die als Ordner neben
der Datenbank liegen; es trägt den Zeitstempel seines Backups und geht mit ihm.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import sqlite3
import threading
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .db import Database, utc_now
from .jobs import JOB_BACKUP, log_failure, record_job, watch_job
from .shared import keep

logger = logging.getLogger(__name__)

_NAME = re.compile(r"^portal-(\d{8}-\d{6})\.sqlite3$")
_UPDATE_NAME = re.compile(r"^portal-vor-update-[0-9A-Za-z._]+-(\d{8}-\d{6})\.sqlite3$")
_GIT_NAME = re.compile(r"^portal-(\d{8}-\d{6})-git\.zip$")
GIT_DIR = "git"
"""Ordner der Repositories neben der Datenbank (git/store.py)."""
UPDATE_KEEP = 3
_STAMP = "%Y%m%d-%H%M%S"
_RUNNING_VERSION_KEY = "PORTAL_RUNNING_VERSION"
"""Wie ``audit._VERSION_KEY``; hier ohne Import, damit backup nicht von audit abhängt."""
_RETRY_SECONDS = 3600
_BUSY_SECONDS = 60
"""So lange wartet der Zeitplan, wenn im Prozess schon ein Backup läuft."""


@dataclass(frozen=True)
class BackupSettings:
    directory: Path
    keep: int = 14
    interval_hours: int = 24


@dataclass(frozen=True)
class BackupResult:
    path: Path
    size_bytes: int
    removed: tuple[str, ...]
    git_bytes: int = 0
    """Größe des ZIP der Repositories; 0, wenn es keine gibt."""


def _backups(directory: Path) -> list[tuple[datetime, Path]]:
    """Vorhandene Backups, das neueste zuerst. Andere Dateien im Ordner zählen nie mit."""
    found: list[tuple[datetime, Path]] = []
    if not directory.is_dir():
        return found
    for path in directory.iterdir():
        match = _NAME.match(path.name)
        if match and path.is_file():
            with contextlib.suppress(ValueError):
                stamp = datetime.strptime(match.group(1), _STAMP).replace(tzinfo=UTC)
                found.append((stamp, path))
    return sorted(found, key=lambda item: item[0], reverse=True)


def newest_backup(directory: Path) -> datetime | None:
    backups = _backups(directory)
    return backups[0][0] if backups else None


def create_backup(
    database_path: Path, directory: Path, *, keep: int, now: datetime | None = None
) -> BackupResult:
    """Schreibt eine Kopie über die Backup-API von SQLite, prüft sie und räumt alte weg.

    Erst die geprüfte Kopie bekommt ihren endgültigen Namen. Scheitert etwas, bleiben die
    vorhandenen Backups unberührt.
    """
    stamp = (now or utc_now()).astimezone(UTC).strftime(_STAMP)
    target = directory / f"portal-{stamp}.sqlite3"
    _write_checked_copy(database_path, target, keep)
    git_bytes = _write_repositories(
        database_path.parent / GIT_DIR, directory / f"portal-{stamp}-git.zip"
    )
    removed = []
    for _, old in _backups(directory)[keep:]:
        _remove_copy(old)
        removed.append(old.name)
    kept = {path.name.removesuffix(".sqlite3") for _, path in _backups(directory)}
    for path in directory.iterdir():
        # Ein ZIP ohne sein Backup der Datenbank ist nicht wiederherstellbar.
        if _GIT_NAME.match(path.name) and path.name.removesuffix("-git.zip") not in kept:
            # missing_ok: Ein zweiter Lauf (Kommandozeile neben dem Dienst) räumt dasselbe weg.
            path.unlink(missing_ok=True)
            removed.append(path.name)
    return BackupResult(
        path=target,
        size_bytes=target.stat().st_size,
        removed=tuple(removed),
        git_bytes=git_bytes,
    )


def _write_repositories(source: Path, target: Path) -> int:
    """ZIP aller Repositories; liefert seine Größe, 0 ohne Repository (dann kein ZIP).

    Je Repository zuerst die Branches, dann die Objekte: git legt Objekte an, bevor es
    einen Branch umsetzt, und ändert sie nie. So fehlt einem gesicherten Branch auch dann
    nichts, wenn während der Sicherung gepusht wird."""
    repos = sorted(path for path in source.glob("*.git") if path.is_dir())
    if not repos:
        return 0
    temporary = target.parent / f".{target.name}.tmp"
    try:
        os.close(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
        # Git-Objekte sind schon gepackt; ein zweites Packen kostet nur Zeit.
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_STORED) as archive:
            for repo in repos:
                # Auch leere Ordner: Ohne sie erkennt git ein leeres Repository nicht.
                files = list(repo.rglob("*"))
                files.sort(
                    key=lambda path: (path.relative_to(repo).parts[0] == "objects", str(path))
                )
                for path in files:
                    if path.name.endswith(".lock") or path.name.startswith("tmp_"):
                        continue
                    # Eine Datei, die ein Push gerade umbenannt hat, ist kein Fehler.
                    with contextlib.suppress(FileNotFoundError):
                        archive.write(path, path.relative_to(source).as_posix())
        with zipfile.ZipFile(temporary) as archive:
            if archive.testzip() is not None:
                raise ValueError("Das ZIP der Repositories ist beschädigt")
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target.stat().st_size


def create_update_backup(
    database_path: Path,
    directory: Path,
    from_version: str,
    *,
    keep: int = UPDATE_KEEP,
    now: datetime | None = None,
) -> BackupResult:
    """Sicherung vor einem Update, im Schema der bisherigen Version.

    Sie liegt neben den regelmäßigen Backups, zählt aber nicht zu ihnen: Die regelmäßige
    Aufbewahrung räumt sie nie weg, und von ihnen bleiben die letzten ``keep``.
    """
    version = re.sub(r"[^0-9A-Za-z.]", "_", from_version.strip())[:40] or "unbekannt"
    stamp = (now or utc_now()).astimezone(UTC).strftime(_STAMP)
    target = directory / f"portal-vor-update-{version}-{stamp}.sqlite3"
    _write_checked_copy(database_path, target, keep)
    removed = []
    for _, old in _update_backups(directory)[keep:]:
        _remove_copy(old)
        removed.append(old.name)
    return BackupResult(path=target, size_bytes=target.stat().st_size, removed=tuple(removed))


FRESH_UPDATE_BACKUP = timedelta(hours=1)
"""So jung darf eine Sicherung vor dem Update sein, damit der Start keine zweite schreibt."""


def stored_value(database_path: Path, key: str) -> str | None:
    """Ein gespeicherter Wert aus ``app_settings``, nur lesend und ohne Migration (auch im
    Schema einer älteren Version). ``None``, wenn es ihn oder die Tabelle nicht gibt."""
    try:
        uri = database_path.resolve().as_uri() + "?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:
        return None
    return str(row[0]) if row and row[0] else None


def _schema_version(path: Path, *, backup: bool = False) -> int | None:
    """``backup``: eine fertige Sicherung, die niemand mehr schreibt. Sie wird mit ``immutable=1``
    gelesen; ``mode=ro`` allein legte bei Kopien im WAL-Modus (bis 3.70.2) ``-wal`` und ``-shm``
    daneben an, die liegen blieben."""
    try:
        uri = path.resolve().as_uri() + ("?mode=ro&immutable=1" if backup else "?mode=ro")
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
            return int(conn.execute("PRAGMA user_version").fetchone()[0])
    except sqlite3.Error:
        return None


def backup_before_migration(
    database_path: Path,
    latest: int,
    *,
    env: dict[str, str] | None = None,
    now: datetime | None = None,
) -> BackupResult | None:
    """Sicherung vor der ersten ausstehenden Migration (seit 3.70.2).

    Bis 3.70.1 migrierte der Start unter Docker ohne Sicherung; sie war ein Handschritt. Jetzt
    sichert der Start selbst, im Schema der bisherigen Version, wenn eine Migration aussteht.
    Keine Sicherung bei einer neuen Datenbank, bei aktuellem Schema und wenn schon eine
    Sicherung vor dem Update desselben Schemas vorliegt, die jünger ist als
    ``FRESH_UPDATE_BACKUP`` (``install.ps1`` und das Update unter Docker sichern vorher; eine
    zweite verdrängte sonst eine ältere aus der Aufbewahrung). Scheitert die Sicherung, wirft
    sie: Dann wird nicht migriert.
    """
    if not database_path.is_file():
        return None
    version = _schema_version(database_path)
    if not version or version >= latest:
        return None
    source = dict(os.environ) if env is None else env
    configured = stored_value(database_path, "BACKUP_DIR") or source.get("BACKUP_DIR", "").strip()
    directory = Path(configured) if configured else database_path.parent / "backup"
    current = now or utc_now()
    if directory.is_dir():
        for stamp, path in _update_backups(directory):
            if current - stamp > FRESH_UPDATE_BACKUP:
                break
            if _schema_version(path, backup=True) == version:
                logger.info("Sicherung vor der Migration liegt schon vor: %s", path.name)
                return None
    previous = stored_value(database_path, _RUNNING_VERSION_KEY) or f"schema{version}"
    result = create_update_backup(database_path, directory, previous, now=current)
    logger.info(
        "Sicherung vor der Migration (Schema %d → %d) geprüft und geschrieben: %s (%d Bytes)",
        version,
        latest,
        result.path,
        result.size_bytes,
    )
    for name in result.removed:
        logger.info("Älteres Backup vor einem Update entfernt: %s", name)
    return result


def _update_backups(directory: Path) -> list[tuple[datetime, Path]]:
    found: list[tuple[datetime, Path]] = []
    for path in directory.iterdir():
        match = _UPDATE_NAME.match(path.name)
        if match and path.is_file():
            with contextlib.suppress(ValueError):
                stamp = datetime.strptime(match.group(1), _STAMP).replace(tzinfo=UTC)
                found.append((stamp, path))
    return sorted(found, key=lambda item: item[0], reverse=True)


def _write_checked_copy(database_path: Path, target: Path, keep: int) -> None:
    """Kopie über die Backup-API von SQLite; erst die geprüfte bekommt ihren Namen.

    Ändert die Quelle nicht, auch nicht ihr Schema.
    """
    if not database_path.is_file():
        raise ValueError(f"Datenbank nicht gefunden: {database_path}")
    if keep < 1:
        raise ValueError("Es muss mindestens ein Backup aufbewahrt werden")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.parent / f".{target.name}.tmp"
    try:
        # Enthält Passwort-Hashes und Zertifikate: erst anlegen mit 0600, dann schreiben. Bis
        # 2.7.0 bekam die Datei ihre Rechte erst nach der Kopie.
        os.close(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
        source = sqlite3.connect(database_path, timeout=30)
        try:
            copy = sqlite3.connect(temporary)
            try:
                source.backup(copy)
                # Die Kopie übernimmt den WAL-Modus der Quelle. Als DELETE ist sie eine einzelne,
                # in sich vollständige Datei, und Lesen legt keine -wal/-shm daneben (bis 3.70.2).
                copy.execute("PRAGMA journal_mode = DELETE")
                check = copy.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                copy.close()
        finally:
            source.close()
        if check != "ok":
            raise ValueError("Die Kopie hat die Integritätsprüfung nicht bestanden")
        # Enthält Passwort-Hashes und Zertifikate; unter Windows gilt die Berechtigung des Ordners.
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
        for suffix in ("-wal", "-shm"):
            Path(f"{temporary}{suffix}").unlink(missing_ok=True)


def _remove_copy(path: Path) -> None:
    """Entfernt eine Sicherung samt -wal/-shm, die bis 3.70.2 beim Lesen entstehen konnten.

    Fehlt sie schon, hat ein zweiter Lauf (Kommandozeile neben dem Dienst) sie entfernt; das
    ist kein Fehler des Backups."""
    path.unlink(missing_ok=True)
    for suffix in ("-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def run_backup(database: Database, database_path: Path, settings: BackupSettings) -> BackupResult:
    """Ein Lauf samt Eintrag für die Seite Info; Fehler gehen an den Aufrufer weiter."""
    try:
        result = create_backup(database_path, settings.directory, keep=settings.keep)
    except (OSError, ValueError, sqlite3.Error, zipfile.BadZipFile) as exc:
        record_job(database, JOB_BACKUP, ok=False, summary=f"fehlgeschlagen: {type(exc).__name__}")
        raise
    megabytes = result.size_bytes / 1024 / 1024
    summary = f"{result.path.name}, {megabytes:.1f} MB"
    if result.git_bytes:
        summary += f"; Repositories {result.git_bytes / 1024 / 1024:.1f} MB"
    record_job(database, JOB_BACKUP, ok=True, summary=summary)
    logger.info("Backup geschrieben: %s (%d Bytes)", result.path, result.size_bytes)
    return result


def _scheduled_backup(database: Database, database_path: Path, settings: BackupSettings) -> bool:
    """Ein Lauf für den Zeitplan; False, wenn im Prozess schon ein Backup läuft.

    Der Neuaufbau der Anwendung beendet den alten Zeitplan, aber nicht dessen laufendes
    Backup im Thread. Das zählt erst als Backup, wenn es fertig ist; ohne die Sperre startete
    der neue Zeitplan sofort ein zweites daneben."""
    lock = keep(database.path, "backup.lock", threading.Lock)
    if not lock.acquire(blocking=False):
        return False
    try:
        run_backup(database, database_path, settings)
        return True
    finally:
        lock.release()


async def run_backup_scheduler(
    database: Database, database_path: Path, settings: BackupSettings
) -> None:
    """Sichert im Abstand der Einstellung, auch wenn das Portal zwischendurch neu startet."""
    interval = timedelta(hours=settings.interval_hours)

    def newest() -> datetime | None:
        try:
            return newest_backup(settings.directory)
        except OSError as exc:  # run_backup kommt nicht dran; ohne Eintrag sähe es niemand
            summary = f"Ordner nicht lesbar: {type(exc).__name__}"
            record_job(database, JOB_BACKUP, ok=False, summary=summary)
            raise

    await asyncio.to_thread(watch_job, database, JOB_BACKUP)
    while True:
        try:
            # Im try: Bis 3.70.1 beendete ein nicht lesbarer Ordner
            # (PermissionError) den Zeitplan still, und es gab bis zum Neustart kein Backup mehr.
            last = await asyncio.to_thread(newest)
            wait = 0.0 if last is None else (last + interval - utc_now()).total_seconds()
            if wait > 0:
                await asyncio.sleep(wait)
                continue
            if not await asyncio.to_thread(_scheduled_backup, database, database_path, settings):
                logger.info("Backup läuft schon; der Zeitplan sieht in Kürze wieder nach")
                await asyncio.sleep(_BUSY_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_failure(logger, JOB_BACKUP, exc)
            await asyncio.sleep(_RETRY_SECONDS)
