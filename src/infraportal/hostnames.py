"""Der Name eines Systems ist ein FQDN: eine Regel für alle Anwendungen (seit 1.33.0).

Gespeichert wird klein geschrieben und ohne Punkt am Ende. Ein Kurzname wird mit den
eingestellten DNS-Suffixen nachgeschlagen (dnslookup); findet das DNS nichts, wird er abgelehnt.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable

from .dnslookup import Lookup, is_hostname, lookup

MAX_LENGTH = 253
TITLE = "Server / System"


class HostnameError(ValueError):
    """Der Name ist kein FQDN und ließ sich nicht ergänzen; die Nachricht ist für die Seite."""


def normalize(raw: str) -> str:
    """Leerraum am Rand weg, klein, ohne Punkt am Ende. Prüft nichts."""
    return raw.strip().rstrip(".").lower()


def is_ip_address(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def is_fqdn(name: str) -> bool:
    """Gültiger DNS-Name mit mindestens einem Punkt, keine IP-Adresse, schon normalisiert."""
    return (
        "." in name
        and name == normalize(name)
        and len(name) <= MAX_LENGTH
        and not is_ip_address(name)
        and is_hostname(name)
    )


def short_name(name: str) -> str:
    """Teil vor dem ersten Punkt, für den Vergleich mit einem Kurznamen."""
    return normalize(name).split(".", 1)[0]


def complete(
    raw: str,
    suffixes: tuple[str, ...] = (),
    *,
    hint: str = "",
    finder: Callable[[str, tuple[str, ...]], Lookup] | None = None,
) -> str:
    """FQDN zu einer Eingabe.

    Ein Name mit Punkt wird nur geprüft. Ein Kurzname wird ergänzt: zuerst aus ``hint`` (dem
    FQDN, den eine Meldung mitbringt), wenn er zum Kurznamen passt, sonst über das DNS mit den
    Suffixen. ``finder`` ersetzt in Tests die Auflösung.
    """
    name = normalize(raw)
    if not name:
        raise HostnameError(f"{TITLE} ist erforderlich")
    if is_ip_address(name):
        raise HostnameError(f"{TITLE}: ein Name ist verlangt, keine IP-Adresse")
    if "." in name:
        if not is_fqdn(name):
            raise HostnameError(f"{TITLE}: „{name}“ ist kein gültiger DNS-Name")
        return name
    if not is_hostname(name):
        raise HostnameError(f"{TITLE}: „{name}“ ist kein gültiger DNS-Name")
    candidate = normalize(hint)
    if is_fqdn(candidate) and short_name(candidate) == name:
        return candidate
    found = (finder or _find)(name, suffixes)
    resolved = normalize(found.name)
    if found.found and is_fqdn(resolved):
        return resolved
    raise HostnameError(
        f"{TITLE}: „{name}“ ist kein vollständiger Name (FQDN) und im DNS nicht zu finden. "
        "Bitte den vollen Namen eintragen, z. B. server01.example.org."
    )


def complete_list(
    names: tuple[str, ...],
    suffixes: tuple[str, ...] = (),
    *,
    stored: tuple[str, ...] = (),
    finder: Callable[[str, tuple[str, ...]], Lookup] | None = None,
) -> tuple[str, ...]:
    """Jeder Eintrag einer Liste als FQDN (Feld „Server / System“ am Zertifikat, seit 1.34.0).

    Ein Eintrag, der schon gespeichert war (``stored``), bleibt, wie er ist: Ältere Kurznamen
    lassen sich so weiter bearbeiten, bis sie bereinigt sind. Doppelte fallen weg. Alle Fehler
    kommen in einer Meldung.
    """
    kept = {item.casefold(): item for item in stored}
    result: list[str] = []
    problems: list[str] = []
    for item in names:
        if item.casefold() in kept:
            name = kept[item.casefold()]
        else:
            try:
                name = complete(item, suffixes, finder=finder)
            except HostnameError as exc:
                problems.append(str(exc).removeprefix(f"{TITLE}: "))
                continue
        if name.casefold() not in {existing.casefold() for existing in result}:
            result.append(name)
    if problems:
        raise HostnameError(f"{TITLE}: " + " ".join(problems))
    return tuple(result)


def _find(name: str, suffixes: tuple[str, ...]) -> Lookup:
    return lookup(name, suffixes)
