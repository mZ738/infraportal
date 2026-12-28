"""Das Wort für eine Gruppe von Benutzern: Team, Sachgebiet, Referat oder Dezernat (seit 5.0.0).

Ein Admin wählt es unter Verwaltung → Allgemein (``TEAM_TERM``). Jeder sichtbare
Text nimmt das Wort von hier, nie als festes Wort:

* In Vorlagen und f-Strings: ``{{ TERM.one }}`` bzw. ``f"{TERM.one} fehlt"``.
* Texte, die beim Import entstehen (Konstanten, Beschreibungen der Einstellungen), stehen als
  gewöhnliche Zeichenkette mit derselben Schreibweise da, ``"{TERM.one} fehlt"``. ``fill`` setzt
  das Wort erst beim Anzeigen ein. Dorthin gehört nur Text aus dem Programm, nie eine Eingabe.

Zur Wahl stehen nur sächliche Wörter: So stimmen Artikel und Adjektive in jedem Satz. Technische
Namen (Metriken, Felder der Schnittstelle, Platzhalter der Ticket-Vorlagen, Köpfe der Exporte,
Schlüssel der Datenbank) heißen unabhängig davon ``sachgebiet`` bzw. ``team``.

Die Wahl gilt für den ganzen Prozess: ``web.app.create_app`` setzt sie, auch beim Neuaufbau nach
dem Speichern einer Einstellung. Ein Blatt ohne Importe aus dem Paket.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Forms:
    one: str
    """Einzahl: „das Team“, „im Team“, „je Team“."""
    genitive: str
    """Zweiter Fall der Einzahl: „die Leitung des Teams“."""
    many: str
    """Mehrzahl: „alle Teams“."""
    dative: str
    """Dritter Fall der Mehrzahl: „in den Teams“."""
    joint: str
    """Vorn in einer Zusammensetzung mit Bindestrich: „Team-Regeln“."""


TERMS: dict[str, Forms] = {
    "team": Forms("Team", "Teams", "Teams", "Teams", "Team"),
    "sachgebiet": Forms("Sachgebiet", "Sachgebiets", "Sachgebiete", "Sachgebieten", "Sachgebiet"),
    "referat": Forms("Referat", "Referats", "Referate", "Referaten", "Referats"),
    "dezernat": Forms("Dezernat", "Dezernats", "Dezernate", "Dezernaten", "Dezernats"),
}
DEFAULT_TERM = "team"
"""Gilt ohne Einstellung. Im Bestand trägt Migration 140 ``sachgebiet`` ein."""
ANY_ONE = tuple(forms.one for forms in TERMS.values())
"""Die Einzahl aller Wörter: für gespeicherte Texte, die unter einer früheren Wahl entstanden."""

_PLACEHOLDER = re.compile(r"\{TERM\.(one|genitive|many|dative|joint)\}")
_active: Forms = TERMS[DEFAULT_TERM]


def configure(term: str) -> None:
    """Setzt das Wort für den Prozess; ein unbekannter Wert ist ein Programmfehler."""
    global _active
    _active = TERMS[term]


class _Current:
    """Die Formen des gerade gewählten Worts, bei jedem Zugriff neu gelesen."""

    @property
    def one(self) -> str:
        return _active.one

    @property
    def genitive(self) -> str:
        return _active.genitive

    @property
    def many(self) -> str:
        return _active.many

    @property
    def dative(self) -> str:
        return _active.dative

    @property
    def joint(self) -> str:
        return _active.joint


TERM = _Current()


def fill(text: str) -> str:
    """Setzt das Wort in einen Text des Programms ein, z. B. ``"{TERM.one} fehlt"``."""
    return _PLACEHOLDER.sub(lambda match: getattr(_active, match.group(1)), text)


class _FilledField:
    """Textfeld einer Dataclass: gespeichert wie geschrieben, gelesen mit eingesetztem Wort."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __get__(self, instance: Any, owner: type | None = None) -> Any:
        return self if instance is None else fill(instance.__dict__[self._name])

    def __set__(self, instance: Any, value: str) -> None:
        instance.__dict__[self._name] = value


def filled[T](*names: str) -> Callable[[type[T]], type[T]]:
    """Über eine Dataclass gesetzt: Die genannten Felder nehmen Texte mit ``{TERM.one}`` an und
    liefern sie mit dem Wort, das beim Lesen gilt."""

    def apply(cls: type[T]) -> type[T]:
        for name in names:
            setattr(cls, name, _FilledField(name))
        return cls

    return apply


def written(instance: object, name: str) -> str:
    """Ein Feld aus ``filled``, wie es geschrieben steht: zum Weiterreichen beim Import."""
    return instance.__dict__[name]


class Titles(Mapping[str, str]):
    """Feste Titel (Feld → Text), deren Wort erst beim Lesen eingesetzt wird.

    Nicht beim Import in ein ``dict`` umwandeln, sonst friert das Wort ein.
    """

    def __init__(self, texts: Mapping[str, str]) -> None:
        self._texts = dict(texts)

    def __getitem__(self, key: str) -> str:
        return fill(self._texts[key])

    def __iter__(self) -> Iterator[str]:
        return iter(self._texts)

    def __len__(self) -> int:
        return len(self._texts)
