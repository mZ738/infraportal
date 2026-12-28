"""Darstellung je Konto (seit 4.10.0): Stil der Startseite, Akzentfarbe, Bewegung.

Jeder Benutzer wählt unter Konto → Darstellung neben Design und Hintergrundbild (repository.py,
backgrounds.py) drei weitere Dinge. Sie stehen als Attribute am ``<html>`` bzw. am ``<main>`` der
Startseite, die Stile lesen sie dort; kein Inline-Style, kein Skript nötig.

- Stil der Startseite (``data-home-style`` am ``<main>``): ein Kachel-Markup für alle Stile
  (templates/_tile.html), die Unterschiede stehen nur in style.css.
- Akzentfarbe (``data-accent`` am ``<html>``): sechs feste Töne, je Design ein Wert (base.css).
  Ohne Attribut gilt Blau wie bisher. Die Farbtöne der Anwendungen und die Farben für Fehler und
  Warnungen bleiben.
- Bewegung (``data-motion="off"`` am ``<html>``): schaltet Einblenden und Anheben ab, zusätzlich
  zur Einstellung des Systems (``prefers-reduced-motion``).
"""

from __future__ import annotations

from typing import TypedDict

HOME_STYLE_CARDS = "A"
HOME_STYLE_CLASSIC = "0"
HOME_STYLES: dict[str, str] = {
    HOME_STYLE_CARDS: "Karten",
    "B": "Lichtschein",
    "D": "Kompakt",
    HOME_STYLE_CLASSIC: "Klassisch",
}
"""Stile der Startseite: Kennung → Beschriftung. 0 gibt es seit 4.13.0 als
„Klassisch“ (das Aussehen bis 4.9).
Ohne Wahl gilt A."""

ACCENTS: dict[str, str] = {
    "": "Blau",
    "teal": "Petrol",
    "violet": "Violett",
    "berry": "Beere",
    "orange": "Orange",
    "green": "Grün",
}
"""Akzentfarben: Kennung → Beschriftung. Leer (Vorgabe) = Blau, die Farbe bis 4.9."""

MOTION_OFF = "off"
MOTIONS: dict[str, str] = {"": "Wie das System", MOTION_OFF: "Aus"}
"""Bewegung: leer (Vorgabe) folgt dem System, off schaltet sie für dieses Konto ab."""


class Look(TypedDict):
    """Was Portal und Anwendungen am ``<html>`` tragen (scope.PortalNav)."""

    theme: str
    accent: str
    motion: str


def valid_home_style(value: object) -> str:
    """Die gespeicherte Wahl oder die Vorgabe, wenn dort nichts Gültiges steht."""
    return value if isinstance(value, str) and value in HOME_STYLES else HOME_STYLE_CARDS
