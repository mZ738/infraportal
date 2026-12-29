"""Ports und Port-Bereiche aus einer Eingabe lesen und wieder als Text schreiben.

Gemeinsam für die Firewall-Regeln (``firewall/validation.py``) und die von Hand gepflegten
Verbindungen der Server (``systems/connection_store.py``). Frei von Seiteneffekten; Fehler sind
ValueError mit einer für Benutzer verständlichen Meldung.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

# [0-9] statt \d: \d akzeptiert auch andere Ziffernsysteme (z. B. arabisch-indische Ziffern).
_PORTS = re.compile(r"^([0-9]{1,5})(?:\s*-\s*([0-9]{1,5}))?$")
MAX_PORT_ITEMS = 50


def _parse_port_item(item: str) -> tuple[int, int]:
    match = _PORTS.match(item)
    if match is None:
        raise ValueError(
            "Port: bitte Zahlen (z. B. 443), Bereiche (z. B. 8000-8100) oder eine Liste "
            "mit Komma (z. B. 22, 443, 8000-8100)"
        )
    first = int(match.group(1))
    last = int(match.group(2)) if match.group(2) is not None else first
    for port in (first, last):
        if not 1 <= port <= 65535:
            raise ValueError("Port muss zwischen 1 und 65535 liegen")
    if last < first:
        raise ValueError("Port-Bereich: der erste Port muss kleiner als der zweite sein")
    return first, last


def parse_ports(value: str) -> tuple[tuple[int, int], ...]:
    """Ports, Bereiche oder eine Liste davon ("22, 443, 8000-8100"); liefert sortierte (von, bis).

    Überlappende und direkt benachbarte Angaben werden zusammengefasst, damit dieselben Ports immer
    gleich gespeichert werden.
    """
    items = [item.strip() for item in value.replace(";", ",").split(",")]
    items = [item for item in items if item]
    if not items:
        raise ValueError("Port ist erforderlich")
    if len(items) > MAX_PORT_ITEMS:
        raise ValueError(f"Port: höchstens {MAX_PORT_ITEMS} Angaben je Regel")
    return merge_ranges(_parse_port_item(item) for item in items)


def merge_ranges(ranges: Iterable[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    """Sortiert Bereiche und fasst überlappende und benachbarte zusammen."""
    merged: list[tuple[int, int]] = []
    for first, last in sorted(ranges):
        if merged and first <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], last))
        else:
            merged.append((first, last))
    return tuple(merged)


def format_port_list(ranges: Iterable[tuple[int, int]]) -> str:
    return ", ".join(format_ports(first, last) for first, last in ranges)


def format_ports(port_from: int, port_to: int) -> str:
    return str(port_from) if port_from == port_to else f"{port_from}-{port_to}"
