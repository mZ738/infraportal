"""Prüfung „Laufzeit: Support-Ende“ (seit 3.72.0), mit Ausnahmen und „geklärt“.

Eine Laufzeit ohne Support ist ein Zustand, kein Ereignis: Er endet erst, wenn die Laufzeit
weg oder aktualisiert ist. Wer ihn zur Kenntnis genommen hat (Ablösung geplant, Risiko
getragen), markiert den Zweig am Server als geklärt. Die Markierung merkt sich, **in welchem
Zustand** sie gesetzt wurde: Wer „Support endet bald“ klärt, hört wieder davon, sobald der
Support tatsächlich endet. Die Ausnahmeliste der Verwaltung nimmt einen Zweig auf allen
Servern aus.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime

from ..db import Database, from_db_timestamp, to_db_timestamp
from .runtime_support import SUPPORT_ENDED, SUPPORT_ENDING, OsSupport, Support, support_of
from .runtimes import PRODUCT_TITLES, Runtime

STATES = (SUPPORT_ENDING, SUPPORT_ENDED)
MAX_REASON = 300

Branch = tuple[str, str]
"""Produkt und Zweig, z. B. (``php``, ``8.1``)."""


@dataclass(frozen=True)
class RuntimeMark:
    state: str
    """``ending`` oder ``ended``: der Zustand, in dem markiert wurde."""
    by: str
    at: datetime
    reason: str = ""

    def covers(self, state: str) -> bool:
        return state == self.state or (state == SUPPORT_ENDING and self.state == SUPPORT_ENDED)


@dataclass(frozen=True)
class RuntimeEntry:
    """Eine Laufzeit eines Servers mit dem Support-Ende, das für sie gilt."""

    runtime: Runtime
    support: Support
    excluded: bool = False
    """Steht in der Ausnahmeliste der Verwaltung."""
    mark: RuntimeMark | None = None
    """Als geklärt markiert, und die Markierung gilt für den jetzigen Zustand."""

    @property
    def open(self) -> bool:
        """Zählt als Befund."""
        return self.support.flagged and not self.excluded and self.mark is None


def excluded(patterns: tuple[str, ...], runtime: Runtime) -> bool:
    """Eintrag der Ausnahmeliste: „PHP 8.1“, „java *“; ohne Groß-/Kleinschreibung."""
    if not patterns:
        return False
    values = {
        runtime.title.casefold(),
        f"{runtime.product} {runtime.cycle}".strip().casefold(),
    }
    return any(
        fnmatch.fnmatchcase(value, pattern.casefold()) for pattern in patterns for value in values
    )


def assess(
    runtimes: Iterable[Runtime],
    today: date,
    *,
    warn_days: int,
    exclude: tuple[str, ...] = (),
    marks: Mapping[Branch, RuntimeMark] | None = None,
    os_name: str = "",
    os_version: str = "",
    os_support: OsSupport | None = None,
) -> tuple[RuntimeEntry, ...]:
    found: list[RuntimeEntry] = []
    for runtime in runtimes:
        support = support_of(
            runtime,
            today,
            warn_days,
            os_name=os_name,
            os_version=os_version,
            os_support=os_support,
        )
        mark = (marks or {}).get((runtime.product, runtime.cycle))
        found.append(
            RuntimeEntry(
                runtime,
                support,
                excluded(exclude, runtime),
                mark if mark is not None and mark.covers(support.state) else None,
            )
        )
    return tuple(found)


def branch_title(product: str, cycle: str) -> str:
    return f"Laufzeit {PRODUCT_TITLES.get(product, product)} {cycle}".strip()


class RuntimeClearedStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def _read(self, system_id: int | None) -> dict[int, dict[Branch, RuntimeMark]]:
        sql = "SELECT system_id, product, cycle, state, reason, set_at, set_by FROM runtime_cleared"
        params: tuple[object, ...] = ()
        if system_id is not None:
            sql += " WHERE system_id = ?"
            params = (system_id,)
        found: dict[int, dict[Branch, RuntimeMark]] = {}
        with self._db.connect() as conn:
            for row in conn.execute(sql, params):
                found.setdefault(row["system_id"], {})[(row["product"], row["cycle"])] = (
                    RuntimeMark(
                        row["state"], row["set_by"], from_db_timestamp(row["set_at"]), row["reason"]
                    )
                )
        return found

    def everything(self) -> dict[int, dict[Branch, RuntimeMark]]:
        return self._read(None)

    def for_system(self, system_id: int) -> dict[Branch, RuntimeMark]:
        return self._read(system_id).get(system_id, {})

    def mark(
        self,
        system_id: int,
        product: str,
        cycle: str,
        state: str,
        *,
        by: str,
        now: datetime,
        reason: str = "",
    ) -> None:
        """Als geklärt markieren; ein früherer Eintrag für den Zweig wird ersetzt."""
        if state not in STATES or product not in PRODUCT_TITLES or not cycle:
            raise ValueError("Unbekannter Zustand oder Zweig.")
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO runtime_cleared (system_id, product, cycle, state, reason, set_at,"
                " set_by) VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (system_id, product, cycle) DO UPDATE SET state = excluded.state,"
                " reason = excluded.reason, set_at = excluded.set_at, set_by = excluded.set_by",
                (system_id, product, cycle, state, reason[:MAX_REASON], to_db_timestamp(now), by),
            )

    def reopen(self, system_id: int, product: str, cycle: str) -> bool:
        """Markierung aufheben; False, wenn es keine gab."""
        with self._db.transaction() as conn:
            done = conn.execute(
                "DELETE FROM runtime_cleared WHERE system_id = ? AND product = ? AND cycle = ?",
                (system_id, product, cycle),
            )
            return done.rowcount > 0


__all__ = [
    "MAX_REASON",
    "STATES",
    "Branch",
    "RuntimeClearedStore",
    "RuntimeEntry",
    "RuntimeMark",
    "assess",
    "branch_title",
    "excluded",
]
