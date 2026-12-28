"""Mitglieder zweier Gruppen gegenüberstellen (seit 3.22.0).

Der Blick von der Gruppe aus. Eine Gruppe zeigt ihre Mitglieder, zwei
Gruppen stehen nebeneinander, etwa ``app1-lesen-01`` gegen ``app1-lesen-02``.
Zusammen gehören zwei Mitglieder, wenn ihr Kontoname gleich ist; Groß- und Kleinschreibung
zählen nicht. Über Domänen hinweg ist das eine Annahme: Gleiche Kontonamen in zwei Domänen
müssen nicht dieselbe Person sein. Die Seite sagt das dazu.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from ..integrations.ldap.directory import AdGroup, AdUser
from .compare import LEFT, RIGHT, SAME

MEMBER_TITLES = {SAME: "in beiden", LEFT: "nur links", RIGHT: "nur rechts"}


@dataclass(frozen=True)
class GroupSide:
    """Eine Seite des Vergleichs: die Eingabe und was das AD dazu geliefert hat."""

    term: str = ""
    domain: str = ""
    group: AdGroup | None = None
    found: tuple[AdUser, ...] = ()
    error: str = ""

    @property
    def asked(self) -> bool:
        return bool(self.term)

    @property
    def label(self) -> str:
        return f"{self.group.name}@{self.group.domain}" if self.group else ""

    def members(self, nested: bool) -> list[AdUser]:
        return [user for user in self.found if nested or not user.via]


@dataclass(frozen=True)
class MemberRow:
    status: str
    left: AdUser | None
    right: AdUser | None

    @property
    def user(self) -> AdUser:
        return self.left or self.right or AdUser("", "")

    @property
    def title(self) -> str:
        return MEMBER_TITLES[self.status]


def align_members(left: Iterable[AdUser], right: Iterable[AdUser]) -> list[MemberRow]:
    """Eine Zeile je Kontoname, sortiert nach dem Konto."""
    lefts = {user.sam.casefold(): user for user in left}
    rights = {user.sam.casefold(): user for user in right}
    rows: list[MemberRow] = []
    for key in sorted(set(lefts) | set(rights)):
        mine, theirs = lefts.get(key), rights.get(key)
        status = SAME if mine and theirs else LEFT if mine else RIGHT
        rows.append(MemberRow(status, mine, theirs))
    return rows


def member_counts(rows: Iterable[MemberRow]) -> dict[str, int]:
    found = dict.fromkeys(MEMBER_TITLES, 0)
    for row in rows:
        found[row.status] += 1
    return found
