"""Namen per DNS auflösen: mit einstellbaren Suffixen, Zeitgrenze und ohne Ausnahme nach außen.

Es wird nur aufgelöst, nie verbunden. Die Überwachung (certificates/monitoring.py) und die
AD-Anbindung lösen für ihre eigenen Zwecke selbst auf.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass

from .env import ConfigError

TIMEOUT_SECONDS = 2.0
"""Je Name; ein hängender Resolver hält die Seite nicht auf."""
BUDGET_SECONDS = 4.0
"""Für alle Kandidaten eines Aufrufs zusammen."""
MAX_SUFFIXES = 10
_MAX_NAME = 253
_LABEL = re.compile(r"^(?!-)[A-Za-z0-9_-]{1,63}(?<!-)$")
WORKERS = 16
"""Threads für ``getaddrinfo``. Ein hängender Aufruf lässt sich nicht abbrechen und belegt seinen
Thread, bis der Resolver aufgibt; bis 3.70.1 waren es 4, und vier Hänger legten jede Auflösung
lahm."""
_POOL = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="dnslookup")
_busy = 0
_busy_lock = threading.Lock()
logger = logging.getLogger(__name__)


def _submit(resolve: Callable[[str], tuple[str, ...]], name: str) -> Future[tuple[str, ...]]:
    """Wie ``_POOL.submit``, zählt aber, wie viele Auflösungen gerade laufen oder warten."""
    global _busy
    with _busy_lock:
        _busy += 1

    def run() -> tuple[str, ...]:
        global _busy
        try:
            return resolve(name)
        finally:
            with _busy_lock:
                _busy -= 1

    future = _POOL.submit(run)

    def cancelled(_: object) -> None:
        global _busy
        if future.cancelled():  # nie gelaufen, also nie abgezogen
            with _busy_lock:
                _busy -= 1

    future.add_done_callback(cancelled)
    return future


@dataclass(frozen=True)
class Lookup:
    """Ergebnis einer Auflösung; ohne Adressen nennt ``reason`` den Grund."""

    name: str
    """Der Name, der aufgelöst wurde (mit Suffix); leer ohne Treffer."""
    addresses: tuple[str, ...] = ()
    reason: str = ""

    @property
    def found(self) -> bool:
        return bool(self.addresses)


def is_hostname(name: str) -> bool:
    if not name or len(name) > _MAX_NAME:
        return False
    return all(_LABEL.match(label) for label in name.split("."))


def parse_suffixes(raw: str | None, key: str = "DNS_SEARCH_SUFFIXES") -> tuple[str, ...]:
    """Suffixe aus der Einstellung: mit Komma getrennt, ohne führenden Punkt, ohne Doppelte."""
    suffixes: list[str] = []
    for part in (raw or "").split(","):
        suffix = part.strip().strip(".").lower()
        if not suffix:
            continue
        if not is_hostname(suffix):
            raise ConfigError(f"{key}: {part.strip()!r} ist kein DNS-Suffix")
        if suffix not in suffixes:
            suffixes.append(suffix)
    if len(suffixes) > MAX_SUFFIXES:
        raise ConfigError(f"{key}: höchstens {MAX_SUFFIXES} Suffixe")
    return tuple(suffixes)


def candidates(name: str, suffixes: tuple[str, ...]) -> list[str]:
    """Kurze Namen erst mit jedem Suffix, dann so, wie sie sind; Namen mit Punkt unverändert."""
    name = name.strip().rstrip(".")
    if "." in name:
        return [name]
    return [f"{name}.{suffix}" for suffix in suffixes] + [name]


def _resolve(name: str) -> tuple[str, ...]:
    """Adressen laut Resolver des Betriebssystems: IPv4 zuerst, ohne Link-Local, ohne Doppelte."""
    found: list[str] = []
    for info in socket.getaddrinfo(name, None, type=socket.SOCK_STREAM):
        address = str(info[4][0]).split("%", 1)[0]
        ip = ipaddress.ip_address(address)
        if ip.is_link_local or ip.is_unspecified:
            continue
        if str(ip) not in found:
            found.append(str(ip))
    return tuple(sorted(found, key=lambda a: (ipaddress.ip_address(a).version, found.index(a))))


def lookup(
    name: str,
    suffixes: tuple[str, ...] = (),
    *,
    resolver: Callable[[str], tuple[str, ...]] | None = None,
) -> Lookup:
    """Löst ``name`` auf. Eine IP-Adresse kommt unverändert zurück."""
    name = name.strip().rstrip(".")
    try:
        return Lookup(name, (str(ipaddress.ip_address(name)),))
    except ValueError:
        pass
    if not is_hostname(name):
        return Lookup("", reason="kein gültiger DNS-Name")
    resolve = resolver or _resolve
    deadline = time.monotonic() + BUDGET_SECONDS
    reason = "nicht auflösbar"
    for candidate in candidates(name, suffixes):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            reason = "Zeitüberschreitung"
            break
        future = _submit(resolve, candidate)
        try:
            addresses = future.result(timeout=min(TIMEOUT_SECONDS, remaining))
        except FutureTimeoutError:
            future.cancel()
            with _busy_lock:
                busy = _busy
            # Sichtbar machen, bevor der Pool voll ist: Hänger bleiben sonst unbemerkt.
            logger.warning(
                "DNS-Auflösung von %s ohne Antwort nach %.1f s (%d Auflösungen laufen oder"
                " warten, %d Threads)",
                candidate,
                min(TIMEOUT_SECONDS, remaining),
                busy,
                WORKERS,
            )
            reason = "Zeitüberschreitung"
            continue
        except (OSError, ValueError, UnicodeError):
            continue
        if addresses:
            return Lookup(candidate, addresses)
    return Lookup("", reason=reason)
