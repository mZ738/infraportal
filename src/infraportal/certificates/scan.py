"""Liste von Adressen einmal scannen (seit 3.68.0): welches Zertifikat liefert jede aus?

Anders als die Überwachung legt der Scan nichts an. Er prüft eine eingefügte Liste
``Host:Port`` einmal, mit denselben Regeln (nur erlaubte Adressen, keine Zertifikatsprüfung), und
zeigt je Adresse, ob das Zertifikat schon im Inventar steht. Aus dem Ergebnis lassen sich
Überwachungsziele anlegen oder Zertifikate ins Inventar übernehmen; beides prüft dann erneut.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime

from .monitoring import (
    MAX_PARALLEL_PROBES,
    RESULT_OK,
    ProbeResult,
    TargetError,
    describe_der,
    normalize_host,
    parse_port,
)

MAX_SCAN = 50
"""Höchstens so viele Adressen je Scan; im schlechtesten Fall 50 / 8 parallel mal 5 s = 35 s."""
SCAN_TIMEOUT_SECONDS = 5.0
MAX_INPUT_CHARS = 20_000

_SEPARATORS = re.compile(r"[\s,;]+")
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)


@dataclass(frozen=True)
class ScanEntry:
    host: str
    port: int

    @property
    def endpoint(self) -> str:
        return f"[{self.host}]:{self.port}" if ":" in self.host else f"{self.host}:{self.port}"


@dataclass(frozen=True)
class ScanRow:
    entry: ScanEntry
    result: str
    error: str = ""
    address: str = ""
    fingerprint: str = ""
    subject: str = ""
    not_after: datetime | None = None
    certificate_id: int | None = None
    monitored: bool = False
    der: bytes | None = field(default=None, repr=False, compare=False)
    """Das ausgelieferte Zertifikat, nur für „Ins Inventar übernehmen“; nie gespeichert."""

    @property
    def ok(self) -> bool:
        return self.result == RESULT_OK


def _split(token: str) -> tuple[str, str]:
    """Host und Port aus ``host``, ``host:port``, ``[v6]:port``, ``v6`` oder einer URL."""
    token = _SCHEME.sub("", token).split("/", 1)[0]
    if token.startswith("["):
        host, _, rest = token[1:].partition("]")
        return host, rest.removeprefix(":")
    if token.count(":") == 1:
        host, _, port = token.partition(":")
        return host, port
    return token, ""  # ohne Port oder eine IPv6-Adresse ohne Klammern


def parse_entries(text: str) -> tuple[list[ScanEntry], list[str]]:
    """Einträge getrennt durch Zeilenumbruch, Leerzeichen, Komma oder Semikolon.

    Ohne Port gilt 443. Doppelte Einträge zählen einmal. Gibt die Einträge und die Fehler je
    ungültigem Eintrag zurück; mehr als ``MAX_SCAN`` Einträge sind ein Fehler.
    """
    if len(text) > MAX_INPUT_CHARS:
        return [], [f"Höchstens {MAX_INPUT_CHARS} Zeichen."]
    entries: list[ScanEntry] = []
    errors: list[str] = []
    for token in _SEPARATORS.split(text.strip()):
        if not token:
            continue
        host_raw, port_raw = _split(token)
        try:
            entry = ScanEntry(normalize_host(host_raw), parse_port(port_raw))
        except TargetError as exc:
            errors.append(f"{token[:80]}: {exc}")
            continue
        if entry not in entries:
            entries.append(entry)
    if not entries and not errors:
        errors.append("Bitte mindestens eine Adresse angeben.")
    if len(entries) > MAX_SCAN:
        errors.append(f"Höchstens {MAX_SCAN} Adressen je Scan, eingegeben sind {len(entries)}.")
    return entries, errors


def scan(
    entries: Iterable[ScanEntry],
    check: Callable[[str, int, float], ProbeResult],
    *,
    inventory: Callable[[str], int | None],
    monitored: set[tuple[str, int]],
) -> list[ScanRow]:
    """Prüft alle Einträge parallel; ``inventory`` liefert die Nummer zu einem Fingerabdruck."""
    wanted = list(entries)[:MAX_SCAN]
    if not wanted:
        return []
    with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_PROBES, len(wanted))) as pool:
        results = list(pool.map(lambda e: check(e.host, e.port, SCAN_TIMEOUT_SECONDS), wanted))
    rows: list[ScanRow] = []
    for entry, result in zip(wanted, results, strict=True):
        watched = (entry.host, entry.port) in monitored
        if result.result != RESULT_OK:
            rows.append(
                ScanRow(entry, result.result, result.error, result.address, monitored=watched)
            )
            continue
        fingerprint, subject, not_after = describe_der(result.der or b"")
        rows.append(
            ScanRow(
                entry,
                result.result,
                address=result.address,
                fingerprint=fingerprint,
                subject=subject,
                not_after=not_after,
                certificate_id=inventory(fingerprint) if fingerprint else None,
                monitored=watched,
                der=result.der,
            )
        )
    return rows
