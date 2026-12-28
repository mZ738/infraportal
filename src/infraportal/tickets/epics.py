"""Sachgebiet eines Epics (seit 4.4.0): eigene zuerst, die übrigen auf Wunsch.

Zugeordnet wird in Tickets → „Epics und Prüfung“ (Admins). Ein Epic ohne Sachgebiet gilt für
alle. Wer auf Sachgebiete eingeschränkt ist, bekommt fremde Epics auch über die Adresse nicht.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace

from ..db import Database
from .tree import Tree


class EpicRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def teams(self) -> dict[int, str]:
        """Nummer des Epics → Sachgebiet; ein Epic ohne Zuordnung fehlt."""
        with self._db.connect() as conn:
            rows = conn.execute("SELECT id, team FROM ticket_epics").fetchall()
        return {row["id"]: row["team"] for row in rows}

    def assign(self, changes: Mapping[int, str]) -> None:
        """Setzt die Sachgebiete; ein leeres hebt die Zuordnung auf."""
        with self._db.transaction() as conn:
            for number, team in changes.items():
                if team:
                    conn.execute(
                        "INSERT INTO ticket_epics (id, team) VALUES (?, ?)"
                        " ON CONFLICT(id) DO UPDATE SET team = excluded.team",
                        (number, team),
                    )
                else:
                    conn.execute("DELETE FROM ticket_epics WHERE id = ?", (number,))

    def member_teams(self, user_id: int) -> tuple[str, ...]:
        """Sachgebiete, denen der Benutzer angehört, auch ohne Einschränkung."""
        with self._db.connect() as conn:
            rows = conn.execute("SELECT team FROM user_teams WHERE user_id = ?", (user_id,))
            return tuple(row["team"] for row in rows)


@dataclass(frozen=True)
class EpicChoice:
    tree: Tree
    """Die Hierarchie mit den Epics, die zur Auswahl stehen: eigene, ohne Zuordnung, übrige."""
    teams: Mapping[int, str] = field(default_factory=dict)
    others: int = 0
    """Epics anderer Sachgebiete, die der Benutzer sehen darf (Schalter „Alle Epics“)."""
    show_all: bool = False


def choose(
    tree: Tree,
    teams: Mapping[int, str],
    own: Collection[str],
    *,
    restricted: bool,
    want_all: bool = False,
    selected: int | None = None,
) -> EpicChoice:
    """Welche Epics jemand sieht. Wer keinem Sachgebiet angehört und nicht eingeschränkt ist,
    sieht alle; ein gewähltes fremdes Epic (Link eines Kollegen) schaltet auf „Alle Epics“."""
    if not restricted and not own:
        return EpicChoice(tree, teams)
    mine = {name.casefold() for name in own}

    def rank(number: int) -> int:
        team = teams.get(number, "")
        return 1 if not team else 0 if team.casefold() in mine else 2

    others = [number for number in tree.roots if rank(number) == 2]
    show_all = bool(others) and not restricted and (want_all or selected in others)
    roots = [number for number in tree.roots if show_all or rank(number) < 2]
    return EpicChoice(
        replace(tree, roots=tuple(sorted(roots, key=rank))),
        teams,
        0 if restricted else len(others),
        show_all,
    )
