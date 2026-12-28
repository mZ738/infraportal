"""Gruppen zweier Benutzer Zeile für Zeile gegenüberstellen.

Über Domänen hinweg heißen gleiche Gruppen oft gleich bis auf eine
Nummer (``app1-lesen-01`` und ``app1-lesen-02``). Solche Gruppen stehen in einer
Zeile, und die Nummer, die abweicht, ist hervorgehoben. Zusammen gehören zwei Namen, wenn sie
gleich sind, sobald jede Ziffernfolge durch einen Platzhalter ersetzt ist; Groß- und
Kleinschreibung zählen nicht.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from ..integrations.ldap.directory import AdGroup

_DIGITS = re.compile(r"\d+")
_SPLIT = re.compile(r"(\d+)")

SAME = "same"
NUMBER = "number"
LEFT = "left"
RIGHT = "right"
STATUS_TITLES = {
    SAME: "gleich",
    NUMBER: "nur die Nummer weicht ab",
    LEFT: "nur links",
    RIGHT: "nur rechts",
}


def pattern(name: str) -> str:
    """``app#-lesen-#`` für ``app1-lesen-01``."""
    return _DIGITS.sub("#", name.casefold())


@dataclass(frozen=True)
class Part:
    text: str
    differs: bool = False


def parts(name: str, other: str | None) -> tuple[Part, ...]:
    """Der Name in Stücken; Ziffernfolgen, die im Gegenüber anders lauten, sind markiert."""
    own = _SPLIT.split(name)
    theirs = _SPLIT.split(other) if other is not None else own
    return tuple(
        Part(text, index % 2 == 1 and index < len(theirs) and theirs[index] != text)
        for index, text in enumerate(own)
        if text
    )


@dataclass(frozen=True)
class Row:
    pattern: str
    status: str
    left: AdGroup | None
    right: AdGroup | None

    @property
    def left_parts(self) -> tuple[Part, ...]:
        return parts(self.left.name, self.right.name if self.right else None) if self.left else ()

    @property
    def right_parts(self) -> tuple[Part, ...]:
        return parts(self.right.name, self.left.name if self.left else None) if self.right else ()

    @property
    def title(self) -> str:
        return STATUS_TITLES[self.status]


def _by_pattern(groups: Iterable[AdGroup]) -> dict[str, list[AdGroup]]:
    found: dict[str, list[AdGroup]] = {}
    for group in groups:
        found.setdefault(pattern(group.name), []).append(group)
    for members in found.values():
        members.sort(key=lambda g: (g.name.casefold(), g.domain))
    return found


def align(left: Iterable[AdGroup], right: Iterable[AdGroup]) -> list[Row]:
    """Zeilen für beide Seiten, sortiert nach dem Muster des Namens.

    Je Muster stehen zuerst die namensgleichen Paare, dann die übrigen der Reihe nach
    nebeneinander („nur die Nummer weicht ab“), zuletzt, was auf einer Seite übrig bleibt.
    """
    lefts, rights = _by_pattern(left), _by_pattern(right)
    rows: list[Row] = []
    for key in sorted(set(lefts) | set(rights)):
        mine, theirs = list(lefts.get(key, [])), list(rights.get(key, []))
        for group in list(mine):
            twin = next((g for g in theirs if g.name.casefold() == group.name.casefold()), None)
            if twin is not None:
                rows.append(Row(key, SAME, group, twin))
                mine.remove(group)
                theirs.remove(twin)
        while mine and theirs:
            rows.append(Row(key, NUMBER, mine.pop(0), theirs.pop(0)))
        rows.extend(Row(key, LEFT, group, None) for group in mine)
        rows.extend(Row(key, RIGHT, None, group) for group in theirs)
    return rows


def counts(rows: Iterable[Row]) -> dict[str, int]:
    found = dict.fromkeys(STATUS_TITLES, 0)
    for row in rows:
        found[row.status] += 1
    return found
