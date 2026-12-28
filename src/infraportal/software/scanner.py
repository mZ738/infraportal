"""Produktordner einlesen: Installer auflisten, nach Temp laden, Prüfsumme und Angaben lesen.

Ordner sind UNC-Pfade (``\\\\server\\freigabe\\produkt``, gelesen über SMB mit dem Lesekonto)
oder absolute lokale Pfade (etwa eine im Container eingebundene Freigabe). Unveränderte Dateien
(gleiche Größe und Änderungszeit) werden nicht erneut geladen.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import tempfile
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PureWindowsPath
from typing import BinaryIO, Protocol, cast

from .. import teamscope
from ..db import Database, utc_now
from ..integrations.smb import client as smb_client
from ..integrations.smb import errors as smb_errors
from ..jobs import JOB_SOFTWARE, run_periodic
from ..shared import keep
from . import installer, versions
from .config import SoftwareSettings, is_unc
from .repository import ORIGIN_ROOT, InstallerFile, Product, SoftwareRepository

logger = logging.getLogger(__name__)
MAX_FILES = 100
"""So viele Installer je Ordner höchstens; weitere bleiben unbeachtet."""
_CHUNK = 1024 * 1024
LOGIN_PAUSE_SECONDS = 300
"""So lange meldet sich ``SmbSource`` nach einer gescheiterten Anmeldung nicht erneut an einem
Server an (wie die Dokumentation, docs/files.py)."""


class SourceError(Exception):
    """Ordner oder Datei nicht lesbar; die Meldung nennt nur Typ und Status, nie Anmeldedaten."""


@dataclass(frozen=True)
class Entry:
    name: str
    is_dir: bool
    size: int
    modified: datetime | None


class Source(Protocol):
    def entries(self, folder: str) -> list[Entry]: ...

    def open(self, folder: str, name: str) -> contextlib.AbstractContextManager[BinaryIO]: ...


def _stamp(seconds: float | None) -> datetime | None:
    if not seconds:
        return None
    return datetime.fromtimestamp(int(seconds), UTC)


class LocalSource:
    def entries(self, folder: str) -> list[Entry]:
        try:
            with os.scandir(folder) as found:
                return [
                    Entry(
                        e.name,
                        e.is_dir(),
                        0 if e.is_dir() else e.stat().st_size,
                        _stamp(e.stat().st_mtime),
                    )
                    for e in found
                ]
        except OSError as exc:
            raise SourceError(f"Ordner nicht lesbar ({type(exc).__name__})") from exc

    @contextlib.contextmanager
    def open(self, folder: str, name: str) -> Iterator[BinaryIO]:
        try:
            handle = Path(folder, name).open("rb")  # noqa: SIM115 - eigene Meldung beim Öffnen
        except OSError as exc:
            raise SourceError(f"Datei nicht lesbar ({type(exc).__name__})") from exc
        with handle:
            yield handle


def _server(path: str) -> str:
    """Server eines UNC-Pfads: aus ``//server/freigabe`` (mit Backslashes) wird ``server``."""
    return PureWindowsPath(path).drive.lstrip("\\").split("\\")[0]


class SmbSource:
    """Liest über SMB mit dem Lesekonto; Anmeldedaten bei jedem Aufruf (auch für DFS-Ziele)."""

    def __init__(self, settings: SoftwareSettings) -> None:
        self._settings = settings
        self._cache: dict = {}
        self._registered: set[str] = set()
        self._paused: dict[str, float] = {}
        self._deadline = smb_client.deadline_seconds(settings.timeout_seconds)
        """Frist je Vorgang, beim Lesen einer Datei ohne Fortschritt."""

    def _connection(self, path: str) -> dict:
        return {
            "username": smb_errors.qualified(self._settings.username, _server(path)),
            "password": self._settings.password,
            "require_signing": True,
            "connection_timeout": self._settings.timeout_seconds,
            "connection_cache": self._cache,
        }

    def _register(self, folder: str) -> None:
        import smbclient  # spät: nur nötig, wenn eine Freigabe genutzt wird

        server = _server(folder)
        key = server.casefold()
        if key in self._registered:
            return
        if not self._settings.has_account:
            raise SourceError("Für die Freigabe fehlt das Lesekonto (Verwaltung → Anbindungen).")
        left = self._paused.get(key, 0.0) - time.monotonic()
        if left > 0:
            # Ein Stammordner mit vielen Produkten auf einem Server hätte sonst eine
            # Fehlanmeldung je Produkt erzeugt, und der Server sperrt Konto oder Adresse.
            raise SourceError(
                f"Anmeldung an {server} gescheitert, neuer Versuch in {int(left) + 1} s"
            )
        try:
            with smb_client.Deadline(self._deadline, self._cache):
                smbclient.register_session(server, **self._connection(folder))
        except Exception as exc:
            self._paused[key] = time.monotonic() + LOGIN_PAUSE_SECONDS
            raise SourceError(
                f"Anmeldung an {server} fehlgeschlagen ({smb_errors.reason(exc)})"
            ) from exc
        self._registered.add(key)
        self._paused.pop(key, None)

    def _failed(self, folder: str, exc: Exception) -> None:
        """Nach einem Fehler der Verbindung (nicht der Datei): Sitzung verwerfen.

        Bis 3.70.1 blieb eine abgerissene Sitzung registriert, und jeder weitere Ordner auf
        demselben Server scheiterte im selben Lauf. Ein ``OSError`` der Bibliothek (NT-Status
        einer Datei, etwa „nicht gefunden“) lässt die Sitzung bestehen.
        """
        if isinstance(exc, OSError) and not isinstance(exc, smb_errors.DeadlineExceeded):
            return
        self._registered.discard(_server(folder).casefold())
        self.close()

    def entries(self, folder: str) -> list[Entry]:
        import smbclient

        self._register(folder)
        try:
            with smb_client.Deadline(self._deadline, self._cache) as deadline:
                result = []
                for e in smbclient.scandir(folder, **self._connection(folder)):
                    deadline.progress()
                    is_dir = e.is_dir()
                    info = None if is_dir else e.stat()
                    result.append(
                        Entry(
                            e.name,
                            is_dir,
                            0 if info is None else int(info.st_size),
                            None if info is None else _stamp(info.st_mtime),
                        )
                    )
                return result
        except Exception as exc:
            self._failed(folder, exc)
            raise SourceError(f"Ordner nicht lesbar ({smb_errors.reason(exc)})") from exc

    @contextlib.contextmanager
    def open(self, folder: str, name: str) -> Iterator[BinaryIO]:
        import smbclient

        self._register(folder)
        path = folder.rstrip("\\") + "\\" + name
        try:
            with smb_client.Deadline(self._deadline, self._cache):
                handle = smbclient.open_file(
                    path, mode="rb", share_access="r", **self._connection(path)
                )
        except Exception as exc:
            self._failed(folder, exc)
            raise SourceError(f"Datei nicht lesbar ({smb_errors.reason(exc)})") from exc
        # Gelesen wird beim Aufrufer: Frist ohne Fortschritt je gelesenem Block.
        try:
            with smb_client.Deadline(self._deadline, self._cache) as deadline, handle:
                yield cast("BinaryIO", smb_client.Watched(handle, deadline))
        except Exception as exc:
            if isinstance(exc, OSError) and not isinstance(exc, smb_errors.DeadlineExceeded):
                raise  # auch das Schreiben der lokalen Kopie; der Aufrufer meldet es selbst
            self._failed(folder, exc)
            raise SourceError(f"Datei nicht lesbar ({smb_errors.reason(exc)})") from exc

    def close(self) -> None:
        import smbclient

        self._registered.clear()
        with contextlib.suppress(Exception):
            smbclient.reset_connection_cache(connection_cache=self._cache)


class Scanner:
    """Liest alle Produkte oder eines; läuft im Hintergrund nie doppelt."""

    def __init__(
        self,
        database: Database,
        settings: SoftwareSettings,
        *,
        local: Source | None = None,
        smb: Source | None = None,
    ) -> None:
        self._repository = SoftwareRepository(database)
        self._settings = settings
        self._local = local
        self._smb = smb
        # Eine Sperre je Datenbank (seit 2.10.0), siehe systems/inventory.py.
        self._lock = keep(database.path, "software.scan.lock", threading.Lock)
        self.last_run: datetime | None = None

    @property
    def running(self) -> bool:
        return self._lock.locked()

    def _sources(self) -> tuple[Source, Source, SmbSource | None]:
        own = None
        smb = self._smb
        if smb is None:
            own = SmbSource(self._settings)
            smb = own
        return (self._local or LocalSource()), smb, own

    def product_count(self) -> int:
        """Zahl der Produkte, die ein Lauf einliest (für die Seite Info)."""
        return len(self._repository.list_products())

    def run(self) -> bool:
        """Alle Produkte einlesen; ``False``, wenn schon ein Lauf läuft."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            return self._run_locked()
        finally:
            self._lock.release()

    @teamscope.unrestricted()
    def _run_locked(self) -> bool:
        """Der Lauf selbst. Die Sperre hält der Aufrufer, und er gibt sie auch frei."""
        local, smb, own = self._sources()
        try:
            self._discover(local, smb)
            for product in self._repository.list_products():
                self._scan(product, local, smb)
        finally:
            if own is not None:
                own.close()
        self.last_run = utc_now()
        return True

    def run_one(self, product_id: int) -> Product | None:
        if not self._lock.acquire(blocking=False):
            return None
        try:
            product = self._repository.get_product(product_id)
            if product is None:
                return None
            local, smb, own = self._sources()
            try:
                self._scan(product, local, smb)
            finally:
                if own is not None:
                    own.close()
            return self._repository.get_product(product_id)
        finally:
            self._lock.release()

    def start_background(self) -> bool:
        """„Jetzt einlesen“: startet den Lauf in einem eigenen Thread und kehrt sofort zurück.
        False, wenn schon einer läuft.

        Die Sperre nimmt schon dieser Aufruf: So meldet ein zweiter Klick sicher „läuft schon“,
        auch bevor der Thread angelaufen ist. Der Thread gibt sie am Ende frei."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            threading.Thread(target=self._background, name="software-scan", daemon=True).start()
        except BaseException:
            self._lock.release()
            raise
        return True

    def _background(self) -> None:
        try:
            self._run_locked()
        except Exception as exc:  # Ein Fehler endet im Protokoll, nicht still im Thread.
            logger.error("Software: Einlesen von Hand (%s)", type(exc).__name__)
        finally:
            self._lock.release()

    def _discover(self, local: Source, smb: Source) -> None:
        """Mit Stammordner: jeder Unterordner wird ein Produkt (außer ausgeblendeten)."""
        root = self._settings.root
        if not root:
            return
        source = smb if is_unc(root) else local
        try:
            folders = [e.name for e in source.entries(root) if e.is_dir]
        except SourceError as exc:
            logger.warning("Stammordner der Software nicht lesbar: %s", exc)
            return
        known = self._repository.known_folders()
        for name in sorted(folders, key=str.casefold):
            folder = root + "\\" + name if is_unc(root) else str(Path(root, name))
            if folder.casefold() in known:
                continue
            self._repository.add_product(name[:120], folder, now=utc_now(), origin=ORIGIN_ROOT)
            logger.info("Software: Produkt %s aus dem Stammordner aufgenommen", name)

    def _scan(self, product: Product, local: Source, smb: Source) -> None:
        source = smb if is_unc(product.folder) else local
        now = utc_now()
        try:
            entries = source.entries(product.folder)
        except SourceError as exc:
            self._repository.store_scan(product.id, None, now=now, error=str(exc))
            logger.warning("Software %s: %s", product.name, exc)
            return
        known = {f.file_name.casefold(): f for f in product.files}
        candidates = sorted(
            (e for e in entries if not e.is_dir and e.name.lower().endswith(installer.EXTENSIONS)),
            key=lambda e: e.name.casefold(),
        )[:MAX_FILES]
        files: list[InstallerFile] = []
        with tempfile.TemporaryDirectory(prefix="infraportal-software-") as temp:
            for entry in candidates:
                old = known.get(entry.name.casefold())
                if (
                    old is not None
                    and old.size_bytes == entry.size
                    and old.modified_at == entry.modified
                    and old.sha256
                ):
                    files.append(old)
                    continue
                files.append(self._read_file(source, product.folder, entry, Path(temp), now))
        self._repository.store_scan(product.id, files, now=now)
        logger.info("Software %s eingelesen: %d Dateien", product.name, len(files))

    def _read_file(
        self, source: Source, folder: str, entry: Entry, temp: Path, now: datetime
    ) -> InstallerFile:
        def failed(reason: str, sha: str = "") -> InstallerFile:
            return InstallerFile(
                entry.name, entry.size, entry.modified, sha, "", "", "", "", "", "", reason, now
            )

        limit = self._settings.max_file_mb * 1024 * 1024
        if entry.size > limit:
            return failed(f"größer als {self._settings.max_file_mb} MB, nicht gelesen")
        # Eigener Dateiname: Der Name aus der Freigabe kommt nicht in einen lokalen Pfad.
        local = temp / ("installer" + Path(entry.name).suffix.lower())
        digest = hashlib.sha256()
        try:
            with source.open(folder, entry.name) as handle, local.open("wb") as out:
                copied = 0
                while chunk := handle.read(_CHUNK):
                    copied += len(chunk)
                    if copied > limit:
                        return failed(f"größer als {self._settings.max_file_mb} MB, nicht gelesen")
                    digest.update(chunk)
                    out.write(chunk)
        except SourceError as exc:
            return failed(str(exc))
        except OSError as exc:
            return failed(f"Kopie nach Temp fehlgeschlagen ({type(exc).__name__})")
        sha = digest.hexdigest().upper()
        try:
            info = installer.read(local)
        except installer.InstallerError as exc:
            return failed(str(exc), sha)
        finally:
            with contextlib.suppress(OSError):
                local.unlink()
        return InstallerFile(
            entry.name,
            entry.size,
            entry.modified,
            sha,
            info.kind,
            versions.text(info.version),
            info.product_name,
            info.publisher,
            info.product_code,
            info.upgrade_code,
            "" if info.version else "Version nicht lesbar",
            now,
        )


async def run_software_scheduler(
    scanner: Scanner, interval_hours: int, database: Database | None = None
) -> None:
    """Kurz nach dem Start einlesen, danach im eingestellten Abstand. Mit ``database`` steht
    der Lauf auf der Seite Info.

    Von einem Fehler steht nur der Typ im Protokoll: Meldungen der SMB-Bibliothek können
    Anmeldedaten wiederholen."""

    def tick() -> str:
        if not scanner.run():
            return "übersprungen, ein Lauf läuft schon"
        return f"{scanner.product_count()} Produkte eingelesen"

    await run_periodic(
        JOB_SOFTWARE,
        tick,
        interval=timedelta(hours=interval_hours).total_seconds(),
        first_delay=60,
        log=logger,
        database=database,
        summary=str,
    )
