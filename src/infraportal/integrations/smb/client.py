"""Fristen für Zugriffe auf Windows-Freigaben (seit 3.70.2)."""

from __future__ import annotations

import contextlib
import threading
import time
from types import TracebackType
from typing import Any

from .errors import DeadlineExceeded


def deadline_seconds(connection_timeout: float) -> float:
    """Frist für einen Vorgang aus der Zeitgrenze des Verbindungsaufbaus: viermal so lang,
    mindestens 60 s. Anmelden heißt Verbindung, Sitzung und Freigabe (drei Antworten)."""
    return max(60.0, 4.0 * connection_timeout)


def drop_connections(cache: dict[str, Any]) -> None:
    """Schließt alle Verbindungen eines Zwischenspeichers sofort, ohne Abmeldung.

    ``smbclient.reset_connection_cache`` meldet erst ab und wartet dabei ohne Frist auf den
    Server; bei einem hängenden Server hinge es selbst. ``disconnect(close=False)`` schließt nur
    den Socket: Der Empfangs-Thread der Bibliothek endet und weckt jeden Aufruf, der auf eine
    Antwort wartet (smbprotocol 1.17.0, ``connection.py``, ``_process_message_thread``).
    """
    for key in list(cache):
        connection = cache.pop(key, None)
        with contextlib.suppress(Exception):
            connection.disconnect(close=False)  # type: ignore[union-attr]


class Deadline:
    """Frist für SMB-Vorgänge.

    smbprotocol 1.17.0 kennt nur eine Zeitgrenze für den Verbindungsaufbau
    (``connection_timeout``). Anmeldung, Freigabe und jeder Lese- und Schreibvorgang warten ohne
    Frist auf die Antwort (``Connection.receive`` mit ``timeout=None``); erst nach zweimal
    600 s ohne Antwort auf ein Echo gibt die Bibliothek die Verbindung auf. Diese Wache schließt
    die Verbindungen von ``cache``, wenn der Block länger als ``seconds`` ohne Fortschritt
    bleibt; der wartende Aufruf scheitert dann, und der Block endet mit ``DeadlineExceeded``.

    Ohne ``progress()`` ist es eine Gesamtfrist. Datenströme melden jeden gelesenen oder
    geschriebenen Block mit ``progress()``; dann zählt die Zeit ohne Fortschritt, und große
    Dateien bleiben möglich.
    """

    def __init__(self, seconds: float, cache: dict[str, Any]) -> None:
        self.seconds = seconds
        self._cache = cache
        self._last = 0.0
        self._done = threading.Event()
        self.fired = False

    def progress(self) -> None:
        self._last = time.monotonic()

    def _watch(self) -> None:
        while True:
            left = self._last + self.seconds - time.monotonic()
            if left <= 0:
                self.fired = True
                drop_connections(self._cache)
                return
            if self._done.wait(left):
                return

    def __enter__(self) -> Deadline:
        self._last = time.monotonic()
        threading.Thread(target=self._watch, name="smb-deadline", daemon=True).start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._done.set()
        if self.fired and exc is not None and not isinstance(exc, DeadlineExceeded):
            # Der Fehler der Bibliothek (meist „Verbindung geschlossen“) ist nur die Folge.
            raise DeadlineExceeded(self.seconds) from None


class Watched:
    """Datei-Objekt, das jeden gelesenen oder geschriebenen Block an eine ``Deadline`` meldet."""

    def __init__(self, handle: Any, deadline: Deadline) -> None:
        self._handle = handle
        self._deadline = deadline

    def read(self, *args: Any) -> Any:
        data = self._handle.read(*args)
        self._deadline.progress()
        return data

    def readinto(self, buffer: Any) -> Any:
        count = self._handle.readinto(buffer)
        self._deadline.progress()
        return count

    def write(self, data: Any) -> Any:
        count = self._handle.write(data)
        self._deadline.progress()
        return count

    def __getattr__(self, name: str) -> Any:
        return getattr(self._handle, name)

    def __enter__(self) -> Watched:
        return self

    def __exit__(self, *exc: object) -> None:
        self._handle.close()
