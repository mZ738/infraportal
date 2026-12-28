"""Dateizugriff der Dokumentation: lokal oder über SMB mit eigenem Konto (seit 3.54.0).

Bis 3.53 las und schrieb die Dokumentation mit dem Konto, unter dem das Portal läuft. Unter
Windows/IIS ist das „Lokaler Dienst“, im Netz anonym: Eine Freigabe auf einem anderen Server
war nicht erreichbar. Ist unter Verwaltung → Anbindungen ein Konto für die
Freigabe eingetragen, gehen UNC-Pfade (``\\\\server\\freigabe\\…``) über ``smbclient`` mit
diesem Konto, auch im Docker-Container. Alles andere bleibt lokal wie bisher.

Jede Methode wirft bei einem Fehler ``OSError`` (``FileExistsError``, wenn ein Name schon
belegt ist). Fehlermeldungen tragen nur den Typ und den NT-Status, nie den Text der Bibliothek:
Der kann den Benutzernamen enthalten (smb_errors.reason).
"""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import stat as stat_module
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import IO, Any, Protocol, TypeVar, cast

from ..integrations.smb import client as smb_client
from ..integrations.smb import errors as smb_errors

_T = TypeVar("_T")
_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class Info:
    is_dir: bool
    size: int
    mtime: float
    """Sekunden seit 1970 (UTC)."""


class Files(Protocol):
    remote: bool
    """True für SMB: Pfade sind keine lokalen Dateien."""

    def join(self, base: str, *parts: str) -> str: ...
    def info(self, path: str) -> Info: ...
    def is_dir(self, path: str) -> bool: ...
    def exists(self, path: str) -> bool: ...
    def listdir(self, path: str) -> list[tuple[str, Info]]: ...
    def read(self, path: str) -> bytes: ...
    def open_read(self, path: str) -> contextlib.AbstractContextManager[IO[bytes]]: ...
    def create(self, path: str, data: bytes) -> None: ...
    def replace_with(self, path: str, data: bytes) -> None: ...
    def write_stream(self, path: str, fill: Callable[[IO[bytes]], object]) -> None: ...
    def makedirs(self, path: str) -> None: ...
    def mkdir(self, path: str) -> None: ...
    def remove(self, path: str) -> None: ...
    def inside(self, path: str, root: str) -> bool: ...
    def local(self, path: str) -> contextlib.AbstractContextManager[Path]: ...


def is_unc(path: str) -> bool:
    return path.replace("/", "\\").startswith("\\\\")


def _draft(name: str) -> str:
    return f".{name}.{os.getpid()}.{threading.get_ident()}.tmp"


class LocalFiles:
    """Wie bis 3.53: mit dem Konto des Portal-Prozesses."""

    remote = False

    def join(self, base: str, *parts: str) -> str:
        return str(Path(base).joinpath(*parts))

    def info(self, path: str) -> Info:
        found = os.stat(path)
        return Info(stat_module.S_ISDIR(found.st_mode), found.st_size, found.st_mtime)

    def is_dir(self, path: str) -> bool:
        try:
            return Path(path).is_dir()
        except OSError:
            return False

    def exists(self, path: str) -> bool:
        try:
            return Path(path).exists()
        except OSError:
            return False

    def listdir(self, path: str) -> list[tuple[str, Info]]:
        found: list[tuple[str, Info]] = []
        with os.scandir(path) as scan:
            for item in scan:
                try:
                    info = item.stat()
                except OSError:
                    continue
                found.append((item.name, Info(item.is_dir(), info.st_size, info.st_mtime)))
        return found

    def read(self, path: str) -> bytes:
        return Path(path).read_bytes()

    @contextlib.contextmanager
    def open_read(self, path: str) -> Iterator[IO[bytes]]:
        with Path(path).open("rb") as handle:
            yield handle

    def create(self, path: str, data: bytes) -> None:
        target = Path(path)
        handle = target.open("xb")  # FileExistsError, wenn es den Namen gibt
        try:
            with handle:
                handle.write(data)
        except OSError:
            with contextlib.suppress(OSError):
                target.unlink()
            raise

    def replace_with(self, path: str, data: bytes) -> None:
        target = Path(path)
        draft = target.with_name(_draft(target.name))
        try:
            draft.write_bytes(data)
            draft.replace(target)
        finally:
            with contextlib.suppress(OSError):
                draft.unlink()

    def write_stream(self, path: str, fill: Callable[[IO[bytes]], object]) -> None:
        """Schreibt über einen Entwurf und ersetzt erst am Ende (ZIP des Notfall-Exports)."""
        target = Path(path)
        draft = target.with_name(_draft(target.name))
        try:
            with draft.open("wb") as handle:
                fill(handle)
            draft.replace(target)
        finally:
            with contextlib.suppress(OSError):
                draft.unlink()

    def makedirs(self, path: str) -> None:
        Path(path).mkdir(parents=True, exist_ok=True)

    def mkdir(self, path: str) -> None:
        Path(path).mkdir()

    def remove(self, path: str) -> None:
        Path(path).unlink(missing_ok=True)

    def inside(self, path: str, root: str) -> bool:
        """Ob ``path`` im Ordner ``root`` bleibt, auch über Verknüpfungen."""
        return Path(path).resolve().is_relative_to(Path(root).resolve())

    @contextlib.contextmanager
    def local(self, path: str) -> Iterator[Path]:
        yield Path(path)


LOGIN_PAUSE_SECONDS = 300
"""So lange versucht ``SmbFiles`` nach einer gescheiterten Anmeldung keine neue (seit 3.54.1)."""


class _LoginPausedError(OSError):
    """Nach einer gescheiterten Anmeldung: kein neuer Versuch bis zum Ende der Pause."""

    def __init__(self, left: float) -> None:
        super().__init__(errno.EIO, f"Anmeldung gescheitert, neuer Versuch in {int(left) + 1} s")


def _server(path: str) -> str:
    """Server eines UNC-Pfads, wie er im Pfad steht."""
    return PureWindowsPath(path).drive.lstrip("\\").split("\\")[0]


class SmbFiles:
    """Über SMB mit dem Konto aus den Einstellungen; Signatur verlangt wie bei Software."""

    remote = True

    def __init__(self, username: str, password: str, timeout: int = 30) -> None:
        self._username = username
        self._password = password
        self._timeout = timeout
        self._deadline = smb_client.deadline_seconds(timeout)
        """Frist je Vorgang, bei Datenströmen ohne Fortschritt."""
        self._cache: dict[str, Any] = {}
        self._registered: set[str] = set()
        self._paused: dict[str, float] = {}
        self._lock = threading.Lock()
        """Schützt nur die Tabellen oben; nie während einer Anmeldung gehalten."""
        self._logins: dict[str, threading.Lock] = {}
        """Eine Sperre je Server für die Anmeldung: Ein langsamer Server
        hält nur Zugriffe auf sich selbst auf, nicht die auf andere."""

    def _connection(self, path: str) -> dict[str, Any]:
        return {
            "username": smb_errors.qualified(self._username, _server(path)),
            "password": self._password,
            "require_signing": True,
            "connection_timeout": self._timeout,
            "connection_cache": self._cache,
        }

    def _paused_for(self, key: str) -> float:
        with self._lock:
            return self._paused.get(key, 0.0) - time.monotonic()

    def _login(self, client: Any, server: str, path: str) -> None:
        """Meldet sich einmal an ``server`` an. Bis 3.70.1 lief das unter einer Sperre für alle
        Server: Ein Server, der nicht antwortete, hielt jeden Dokumentzugriff auf."""
        key = server.casefold()
        with self._lock:
            if key in self._registered:
                return
            login = self._logins.setdefault(key, threading.Lock())
        with login:
            # Wer hier gewartet hat, findet die Anmeldung des Vorgängers oder dessen Pause vor.
            left = self._paused_for(key)
            if left > 0:
                raise _LoginPausedError(left)
            with self._lock:
                if key in self._registered:
                    return
            try:
                client.register_session(server, **self._connection(path))
            except Exception:
                with self._lock:
                    self._paused[key] = time.monotonic() + LOGIN_PAUSE_SECONDS
                raise
            with self._lock:
                self._registered.add(key)
                self._paused.pop(key, None)

    def _call(self, path: str, action: Callable[[Any, smb_client.Deadline], _T]) -> _T:
        """Meldet sich einmal je Server an und führt ``action(smbclient, frist)`` aus. Jeder
        Fehler wird ein ``OSError`` ohne den Text der Bibliothek, eine überschrittene Frist ein
        ``TimeoutError``."""
        import smbclient  # spät: nur nötig, wenn eine Freigabe genutzt wird

        server = _server(path)
        left = self._paused_for(server.casefold())
        if left > 0:
            # Kein neuer Versuch: Jeder Seitenaufruf wäre sonst eine Fehlanmeldung, und der
            # Server sperrt Konto oder Adresse.
            raise _LoginPausedError(left)
        try:
            with smb_client.Deadline(self._deadline, self._cache) as deadline:
                self._login(smbclient, server, path)
                return action(smbclient, deadline)
        except (FileExistsError, _LoginPausedError):
            raise
        except smb_errors.DeadlineExceeded as exc:
            # Die Frist hat alle Verbindungen geschlossen; beim nächsten Zugriff wird neu
            # angemeldet.
            with self._lock:
                self._registered.clear()
            raise TimeoutError(errno.ETIMEDOUT, smb_errors.reason(exc)) from None
        except OSError as exc:
            code = exc.errno
            if code == errno.EEXIST:
                raise FileExistsError(errno.EEXIST, smb_errors.reason(exc)) from None
            if code == errno.ENOENT:
                raise FileNotFoundError(errno.ENOENT, smb_errors.reason(exc)) from None
            raise OSError(code, smb_errors.reason(exc)) from None
        except Exception as exc:  # Anmeldung, Verbindung, Protokoll: alles ein OSError
            # Eine abgerissene Verbindung bliebe sonst im Zwischenspeicher; beim nächsten
            # Zugriff wird neu angemeldet.
            self.close()
            raise OSError(errno.EIO, smb_errors.reason(exc)) from None

    def join(self, base: str, *parts: str) -> str:
        return "\\".join((base.rstrip("\\"), *parts)) if parts else base

    def info(self, path: str) -> Info:
        found = self._call(path, lambda c, _: c.stat(path, **self._connection(path)))
        return Info(stat_module.S_ISDIR(found.st_mode), int(found.st_size), float(found.st_mtime))

    def is_dir(self, path: str) -> bool:
        try:
            return self.info(path).is_dir
        except OSError:
            return False

    def exists(self, path: str) -> bool:
        try:
            self.info(path)
        except OSError:
            return False
        return True

    def listdir(self, path: str) -> list[tuple[str, Info]]:
        def scan(client: Any, deadline: smb_client.Deadline) -> list[tuple[str, Info]]:
            found: list[tuple[str, Info]] = []
            for item in client.scandir(path, **self._connection(path)):
                deadline.progress()
                # Verknüpfungen auf der Freigabe folgt das Portal nicht (wie lokal: nicht
                # aus dem Ordner hinaus).
                if item.is_symlink():
                    continue
                info = item.stat()
                found.append(
                    (item.name, Info(item.is_dir(), int(info.st_size), float(info.st_mtime)))
                )
            return found

        return self._call(path, scan)

    def read(self, path: str) -> bytes:
        def load(client: Any, deadline: smb_client.Deadline) -> bytes:
            with client.open_file(path, mode="rb", share_access="r", **self._connection(path)) as f:
                watched = smb_client.Watched(f, deadline)
                return b"".join(iter(lambda: watched.read(_CHUNK), b""))

        return self._call(path, load)

    @contextlib.contextmanager
    def open_read(self, path: str) -> Iterator[IO[bytes]]:
        handle = self._call(
            path,
            lambda c, _: c.open_file(path, mode="rb", share_access="r", **self._connection(path)),
        )
        # Gelesen wird beim Aufrufer, außerhalb von _call: eigene Frist ohne Fortschritt.
        try:
            with smb_client.Deadline(self._deadline, self._cache) as deadline, handle:
                yield cast("IO[bytes]", smb_client.Watched(handle, deadline))
        except smb_errors.DeadlineExceeded as exc:
            with self._lock:
                self._registered.clear()
            raise TimeoutError(errno.ETIMEDOUT, smb_errors.reason(exc)) from None

    def create(self, path: str, data: bytes) -> None:
        def write(client: Any, _: smb_client.Deadline) -> None:
            with client.open_file(path, mode="xb", **self._connection(path)) as handle:
                handle.write(data)

        try:
            self._call(path, write)
        except FileExistsError:
            raise
        except OSError:
            with contextlib.suppress(OSError):
                self.remove(path)
            raise

    def replace_with(self, path: str, data: bytes) -> None:
        self.write_stream(path, lambda handle: handle.write(data))

    def write_stream(self, path: str, fill: Callable[[IO[bytes]], object]) -> None:
        folder, _, name = path.rpartition("\\")
        draft = f"{folder}\\{_draft(name)}"

        def write(client: Any, deadline: smb_client.Deadline) -> None:
            with client.open_file(draft, mode="wb", **self._connection(path)) as handle:
                fill(cast("IO[bytes]", smb_client.Watched(handle, deadline)))
            client.replace(draft, path, **self._connection(path))

        try:
            self._call(path, write)
        finally:
            with contextlib.suppress(OSError):
                self.remove(draft)

    def makedirs(self, path: str) -> None:
        self._call(path, lambda c, _: c.makedirs(path, exist_ok=True, **self._connection(path)))

    def mkdir(self, path: str) -> None:
        self._call(path, lambda c, _: c.mkdir(path, **self._connection(path)))

    def remove(self, path: str) -> None:
        with contextlib.suppress(FileNotFoundError):
            self._call(path, lambda c, _: c.remove(path, **self._connection(path)))

    def inside(self, path: str, root: str) -> bool:
        """Die Ebenen prüft ``store.clean`` (kein ``..``); Verknüpfungen lässt ``listdir``
        aus. Hier bleibt der Vergleich der Zeichenkette."""
        wanted = root.rstrip("\\").casefold()
        here = path.casefold()
        return here == wanted or here.startswith(wanted + "\\")

    @contextlib.contextmanager
    def local(self, path: str) -> Iterator[Path]:
        """Kopie in einer temporären Datei, für Programme, die einen Pfad brauchen
        (Tesseract, Word, PDF, ZIP). Wird danach gelöscht."""
        suffix = PureWindowsPath(path).suffix
        handle = tempfile.NamedTemporaryFile(  # noqa: SIM115 - wird unten selbst gelöscht
            prefix="doku-", suffix=suffix, delete=False
        )
        target = Path(handle.name)
        try:
            with handle, self.open_read(path) as source:
                shutil.copyfileobj(source, handle, 1024 * 1024)
            yield target
        finally:
            with contextlib.suppress(OSError):
                target.unlink()

    def close(self) -> None:
        import smbclient

        with self._lock:
            self._registered.clear()
        # Außerhalb der Sperre: Das Abmelden wartet auf den Server.
        with contextlib.suppress(Exception):
            smbclient.reset_connection_cache(connection_cache=self._cache)


def files_for(path: str, smb_files: SmbFiles | None) -> Files:
    """SMB für einen UNC-Pfad, wenn ein Konto eingetragen ist; sonst lokal."""
    if smb_files is not None and is_unc(path):
        return smb_files
    return LocalFiles()
