"""Bestandszahlen der Berichte zum Stichtag (Tabelle ``report_daily``).

Ein Bericht über einen vergangenen Zeitraum soll morgen dasselbe zeigen wie heute. Server,
Zertifikate, Firewall-Regeln und beobachtete Gruppen haben keinen eigenen Verlauf; das Portal hält
ihre Zahlen deshalb je Tag fest (:func:`record`, stündlich, der letzte Stand des Tages bleibt).

- **Laufender Zeitraum:** live gezählt.
- **Vergangener Zeitraum:** der letzte festgehaltene Stand darin, mit seinem Tag.
- **Ohne Stand** (etwa vor dem ersten Lauf): die heutigen Zahlen, ``missing`` sagt es der Seite.

Gezählt wird immer mit denselben Abfragen (:func:`_count`), je Team unter dessen Einschränkung
(``teamscope``). So stimmt der Stand je Team mit dem überein, was ein Eingeschränkter live sieht.
Die Zeile ohne Team zählt alle Einträge für sich, statt die Teams zusammenzuzählen.

Tickets fehlen hier: Azure DevOps liefert sie je Projekt, ein Team haben sie nicht.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date, timedelta

from .. import teamscope
from ..db import Database
from .period import Period

KEEP_DAYS = 400
"""Wie die Zählerstände der Ticket-Übersicht: reicht für die zwölf wählbaren Monate."""
SOON_DAYS = 30
MATURITY_GOOD = 90
MATURITY_FAIR = 70
"""Wie ``systems.maturity.GOOD``/``FAIR`` (ein Test hält beide gleich); Berichte dürfen die
Anwendung Server / Systeme nicht importieren (Importgrenzen)."""

SYSTEMS = "systems"
CERTIFICATES = "certificates"
CERTIFICATES_EXPIRED = "certificates_expired"
CERTIFICATES_SOON = "certificates_soon"
FIREWALL_RULES = "firewall_rules"
CHECKS = "firewall_checks"
CHECKS_CLOSED = "firewall_checks_closed"
CHECKS_FAILED = "firewall_checks_failed"
WATCHED_GROUPS = "adwatch_groups"
RATED = "maturity_rated"
SCORES = "maturity_scores"
"""Summe der Prozentwerte; geteilt durch ``RATED`` ergibt sie den Durchschnitt, auch über mehrere
Teams."""
MISSING_NOTE = (
    "Für diesen Zeitraum hat das Portal keinen Bestand festgehalten. Bestandszahlen (Server,"
    " Zertifikate, Firewall-Regeln, beobachtete Gruppen) sind deshalb von heute, nicht vom Ende"
    " des Zeitraums."
)
GOOD, FAIR, WEAK = "maturity_good", "maturity_fair", "maturity_weak"


@dataclass(frozen=True)
class Stock:
    values: Mapping[str, int]
    day: date | None = None
    """Der Tag des festgehaltenen Standes; None = live gezählt."""
    missing: bool = False
    """Der Zeitraum ist vorbei, aber ohne Stand: Die Zahlen sind von heute."""

    def __getitem__(self, name: str) -> int:
        return self.values.get(name, 0)

    @property
    def label(self) -> str:
        """Wovon die Zahl ist, für einen vergangenen Zeitraum; leer im laufenden."""
        if self.day is not None:
            return f"am {self.day:%d.%m.%Y}"
        return "heute" if self.missing else ""


def _scoped(team: str):  # type: ignore[no-untyped-def]
    return teamscope.restricted((team,)) if team else nullcontext()


def _count(conn: sqlite3.Connection, day: date) -> dict[str, int]:
    """Die Zahlen der sichtbaren Einträge; „abgelaufen“ gilt am Ende von ``day``."""

    def one(query: str, *params: object) -> int:
        return int(conn.execute(query, params).fetchone()[0] or 0)

    after = (day + timedelta(days=1)).isoformat()
    soon = (day + timedelta(days=1 + SOON_DAYS)).isoformat()
    live = "SELECT COUNT(*) FROM certificates WHERE archived = 0"
    checks = {
        row["result"]: int(row["n"])
        for row in conn.execute(
            "SELECT result, COUNT(*) AS n FROM firewall_rule_checks GROUP BY result"
        )
    }
    return {
        SYSTEMS: one("SELECT COUNT(*) FROM systems"),
        CERTIFICATES: one(live),
        CERTIFICATES_EXPIRED: one(live + " AND not_after < ?", after),
        CERTIFICATES_SOON: one(live + " AND not_after >= ? AND not_after < ?", after, soon),
        FIREWALL_RULES: one("SELECT COUNT(*) FROM firewall_rules"),
        CHECKS: sum(checks.values()),
        CHECKS_CLOSED: checks.get("closed", 0),
        CHECKS_FAILED: checks.get("error", 0),
        WATCHED_GROUPS: one("SELECT COUNT(*) FROM adwatch_groups"),
    }


def _maturity(
    scores: Mapping[int, int], systems: Collection[int], capped: Collection[int] = ()
) -> dict[str, int]:
    found = {system: score for system, score in scores.items() if system in systems}
    good = sum(score >= MATURITY_GOOD and system not in capped for system, score in found.items())
    weak = sum(score < MATURITY_FAIR for score in found.values())
    return {
        RATED: len(found),
        SCORES: sum(found.values()),
        GOOD: good,
        FAIR: len(found) - good - weak,
        WEAK: weak,
    }


def record(
    database: Database,
    day: date,
    scores: Iterable[tuple[int, int | None]] | None = None,
    capped: Collection[int] = (),
) -> int:
    """Hält den Stand des Tages fest, je Team und für alle zusammen; ein zweiter Lauf am selben
    Tag ersetzt den ersten. ``scores``: Reifegrad je System in Prozent (None = keiner);
    ``capped``: Systeme, deren Stufe trotz des Prozentwerts höchstens „mittel“ ist. Liefert die
    Zahl der Teams."""
    rated = {system: score for system, score in scores or () if score is not None}
    with teamscope.unrestricted():
        with database.connect() as conn:
            names = [
                row["team"]
                for row in conn.execute(
                    "SELECT team FROM servers UNION SELECT team FROM certificates"
                    " UNION SELECT team FROM adwatch_groups"
                )
            ]
        # Verschiedene Schreibweisen sind ein Team (NOCASE), wie in teamscope.
        teams = {name.casefold(): name for name in names if name.strip()}
        rows: list[tuple[str, str, str, int]] = []
        for team in ("", *teams.values()):
            with _scoped(team), database.read_snapshot() as conn:
                values = _count(conn, day)
                visible = {row["id"] for row in conn.execute("SELECT id FROM systems")}
            values |= _maturity(rated, visible, capped)
            rows += [(day.isoformat(), team, name, value) for name, value in values.items()]
        oldest = (day - timedelta(days=KEEP_DAYS)).isoformat()
        with database.transaction() as conn:
            conn.execute(
                "DELETE FROM report_daily WHERE day = ? OR day < ?", (day.isoformat(), oldest)
            )
            conn.executemany(
                "INSERT INTO report_daily (day, team, name, value) VALUES (?, ?, ?, ?)", rows
            )
    return len(teams)


def _team_filter(team: str) -> tuple[str, tuple[str, ...]]:
    """Welche Zeilen gelten: ein Team, für Eingeschränkte ihre Teams (die View lässt nur die
    durch), sonst die Zeile über alle."""
    if team:
        return "team = ?", (team,)
    return ("team <> ''" if teamscope.current() is not None else "team = ''"), ()


def at(database: Database, period: Period, team: str = "") -> Stock:
    """Der Bestand am Ende des Zeitraums; im laufenden der von jetzt."""
    day = None
    if not period.running:
        # Ob es den Tag gibt, hängt nicht am Team: Ein Team ohne Einträge hat keine Zeilen, sein
        # Stand ist trotzdem bekannt, nämlich null.
        with teamscope.unrestricted(), database.connect() as conn:
            day = conn.execute(
                "SELECT MAX(day) FROM report_daily WHERE day BETWEEN ? AND ?",
                (period.first.isoformat(), period.last.isoformat()),
            ).fetchone()[0]
    if day is None:
        with _scoped(team), database.connect() as conn:
            return Stock(_count(conn, period.last), missing=not period.running)
    where, params = _team_filter(team)
    with database.connect() as conn:
        rows = conn.execute(
            f"SELECT name, SUM(value) AS value FROM report_daily WHERE day = ? AND {where}"  # noqa: S608 - feste Bedingung, Werte als Parameter
            " GROUP BY name",
            (day, *params),
        ).fetchall()
    return Stock({row["name"]: int(row["value"]) for row in rows}, date.fromisoformat(day))


def maturity_days(database: Database, period: Period, team: str = "") -> list[sqlite3.Row]:
    """Reifegrad je Tag eines Teams bzw. der eigenen Teams: ``day``, ``value`` (Durchschnitt),
    ``good``, ``fair``, ``weak``. Den Verlauf über alle führt ``maturity_daily``."""
    where, params = _team_filter(team)
    with database.connect() as conn:
        return conn.execute(
            "SELECT day, CAST(ROUND(1.0 * SUM(CASE name WHEN ? THEN value END)"  # noqa: S608 - feste Bedingung, Werte als Parameter
            " / SUM(CASE name WHEN ? THEN value END)) AS INTEGER) AS value,"
            " SUM(CASE name WHEN ? THEN value END) AS good,"
            " SUM(CASE name WHEN ? THEN value END) AS fair,"
            " SUM(CASE name WHEN ? THEN value END) AS weak"
            f" FROM report_daily WHERE day BETWEEN ? AND ? AND {where}"
            " GROUP BY day HAVING SUM(CASE name WHEN ? THEN value END) > 0 ORDER BY day",
            (
                SCORES,
                RATED,
                GOOD,
                FAIR,
                WEAK,
                period.first.isoformat(),
                period.last.isoformat(),
                *params,
                RATED,
            ),
        ).fetchall()
