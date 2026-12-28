"""Versionen vergleichen: numerisch, auf vier Stellen gebracht.

Gemessen: Der Text „ProductVersion“ einer EXE ist frei
wählbar (Notepad++ 8.9.9.1 meldet ``8.991``), die Registry kürzt Nullen am Ende (``8.9`` statt
``8.9.0.0``) und Windows Installer beachtet bei MSI die vierte Stelle nicht. Verglichen wird
deshalb die numerische Dateiversion, fehlende Stellen zählen als 0, bei MSI nur drei Stellen.
"""

from __future__ import annotations

import re

Version = tuple[int, int, int, int]

_NUMBERS = re.compile(r"\d+")
_LEADING = re.compile(r"^\s*v?(\d+(?:[.,]\d+){0,3})")


def parse(text: str) -> Version | None:
    """``"8.9.8"`` → (8, 9, 8, 0). Nur der führende Zahlenteil zählt; ohne Zahl ``None``."""
    match = _LEADING.match(text or "")
    if match is None:
        return None
    parts = [int(part) for part in _NUMBERS.findall(match.group(1))][:4]
    if any(part > 0xFFFF_FFFF for part in parts):
        return None
    while len(parts) < 4:
        parts.append(0)
    return (parts[0], parts[1], parts[2], parts[3])


def text(version: Version | None) -> str:
    """(8, 9, 9, 1) → ``"8.9.9.1"``; Nullen am Ende fallen weg, mindestens zwei Stellen."""
    if version is None:
        return ""
    parts = list(version)
    while len(parts) > 2 and parts[-1] == 0:
        parts.pop()
    return ".".join(str(part) for part in parts)


def parts(text: str) -> int:
    """Zahl der Stellen, die der Text nennt: ``"8.9.9"`` → 3; ohne Zahl 0."""
    match = _LEADING.match(text or "")
    return len(_NUMBERS.findall(match.group(1))) if match else 0


def key(version: Version, *, msi: bool) -> Version:
    """Vergleichsschlüssel; bei MSI ohne vierte Stelle."""
    return (version[0], version[1], version[2], 0) if msi else version


def is_newer(
    available: Version, installed: Version, *, msi: bool, installed_parts: int = 4
) -> bool:
    """Ist ``available`` neuer als ``installed``?

    Seit 3.45.0: Nennt die Registry genau drei Stellen und stimmen sie mit dem Paket überein,
    gilt die Installation als aktuell. Manche EXE (Dateiversion ``8.9.9.1``) tragen nur
    ``8.9.9`` ein; bis dahin blieb danach „Update verfügbar“ stehen. Der seltene
    Gegenfall, wirklich ``8.9.9.0`` installiert und ``8.9.9.1`` verfügbar, fällt damit nicht auf.
    """
    if installed_parts == 3 and available[:3] == installed[:3]:
        return False
    return key(available, msi=msi) > key(installed, msi=msi)
