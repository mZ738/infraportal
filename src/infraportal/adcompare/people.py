"""AD-Vergleich: Sollvorlagen gegen viele Personen prüfen (docs/ad-vergleich.md).

Die Personen kommen aus einer Liste von Konten oder sind die Mitglieder einer Gruppe. Je Person
liest das Portal ihre Gruppen wie für eine einzelne; heraus kommt eine Tabelle
mit einer Zeile je Person und einer Spalte je Gruppe.

Die Last am AD ist begrenzt: höchstens :data:`MAX_PEOPLE` Personen, eine Abfrage zugleich, nach
:data:`MAX_SECONDS` und nach :data:`MAX_FAILURES` Fehlern in Folge hört sie auf.
Wer deshalb nicht gelesen wurde, steht mit dem Grund da und nie mit „fehlt“.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from ..integrations.ldap.directory import DirectoryError, UserGroups
from .targets import STATE_MISSING, Target, TargetRow, check

MAX_PEOPLE = 50
MAX_ACCOUNT = 100
MAX_SECONDS = 90.0
MAX_FAILURES = 3
NOT_FOUND = "Konto nicht gefunden oder nicht eindeutig"
OUT_OF_TIME = "nicht gelesen: Die Abfrage dauerte zu lange"


class PeopleError(ValueError):
    """Eingabe ungültig oder zu viele Personen; der Text nennt den Grund."""


@dataclass(frozen=True)
class PersonRow:
    account: str
    name: str = ""
    domain: str = ""
    states: tuple[TargetRow, ...] = ()
    """Je Gruppe der Vorlagen, in deren Reihenfolge; leer, wenn die Person nicht gelesen ist."""
    problem: str = ""

    @property
    def missing(self) -> int:
        return sum(row.state == STATE_MISSING for row in self.states)


def too_many(what: str) -> PeopleError:
    return PeopleError(
        f"{what} Geprüft werden höchstens {MAX_PEOPLE} auf einmal; das AD wurde dafür"
        " nicht nach Gruppen gefragt."
    )


def parse_people(raw: str) -> tuple[str, ...]:
    """Ein Konto je Zeile; Leerzeilen und Dopplungen (ohne Groß-/Kleinschreibung) fallen weg."""
    found: dict[str, str] = {}
    for line in raw.splitlines():
        name = line.strip()
        if len(name) > MAX_ACCOUNT:
            raise PeopleError(f"Ein Konto darf höchstens {MAX_ACCOUNT} Zeichen haben.")
        if name:
            found.setdefault(name.casefold(), name)
    if not found:
        raise PeopleError("Bitte mindestens ein Konto eintragen, eins je Zeile, oder eine Gruppe.")
    if len(found) > MAX_PEOPLE:
        raise too_many(f"Die Liste nennt {len(found)} Konten.")
    return tuple(found.values())


def check_people(
    target: Target,
    accounts: Iterable[str],
    domain: str,
    user_groups: Callable[[str, str], UserGroups | None],
    *,
    clock: Callable[[], float] = time.monotonic,
) -> list[PersonRow]:
    """Eine Zeile je Konto, in der Reihenfolge der Eingabe."""
    rows: list[PersonRow] = []
    start, failures, reason = clock(), 0, ""
    for account in accounts:
        if failures >= MAX_FAILURES or clock() - start > MAX_SECONDS:
            rows.append(PersonRow(account, problem=reason or OUT_OF_TIME))
            continue
        try:
            found = user_groups(account, domain)
        except DirectoryError as exc:
            failures, reason = failures + 1, f"nicht gelesen: {exc}"
            rows.append(PersonRow(account, problem=reason))
            continue
        failures, reason = 0, ""
        if found is None:
            rows.append(PersonRow(account, problem=NOT_FOUND))
            continue
        result = check(target, found)
        # Eine abgeschnittene Liste belegt kein „fehlt“.
        problem = "Gruppenliste unvollständig" if found.truncated and result.missing else ""
        rows.append(
            PersonRow(
                found.user.sam,
                found.user.display_name,
                found.domain,
                () if problem else result.rows,
                problem,
            )
        )
    return rows
