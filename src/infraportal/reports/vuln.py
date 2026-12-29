"""Schwachstellenbericht je Monat oder Woche, druckbar (seit 3.27.0).

Liest den gespeicherten Stand der Anwendung Schwachstellen: je Tag die
offenen Funde (``vuln_daily``), je Tag neu und geschlossen (``vuln_changes``) und die Funde
selbst für die Ranglisten. Wer die Anwendung nicht öffnen darf, bekommt den Bericht nicht.

Seit 3.31.0 dazu aus der ersten Sichtung je Fund: wie viele Funde über den
ganzen Zeitraum offen blieben („unverändert“) und wie lange die am Ende offenen schon bestehen.
Am Ende offen heißt: heute offen oder erst nach dem Zeitraum behoben. Behobene Funde löscht die
Anwendung nach ``VULN_KEEP_FIXED_DAYS``; für ältere Zeiträume fallen beide Zahlen zu niedrig aus.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import timedelta

from .. import teamscope
from ..db import Database
from ..vulnerabilities.config import SEVERITY_TITLES
from .overview import DOWN, Series, make_series
from .period import Period

SEVERITIES = (4, 3, 2, 1)
TOP = 10
AGE_DAYS = (30, 90)
AGE_TITLES = ("unter 30 Tage", "30 bis 90 Tage", "über 90 Tage")


@dataclass(frozen=True)
class SeverityRow:
    severity: int
    title: str
    start: int | None
    end: int | None
    new: int
    closed: int
    found: int
    """Im Zeitraum zum ersten Mal gesehen."""
    fixed: int
    """Im Zeitraum als behoben festgehalten."""
    unchanged: int = 0
    """Schon vor dem Zeitraum gesehen und am Ende noch offen."""
    ages: tuple[int, ...] = (0, 0, 0, 0)
    """Am Ende offen, nach Alter seit der ersten Sichtung (``AGE_TITLES``), zuletzt ohne Datum."""

    @property
    def aged(self) -> int:
        return sum(self.ages)

    @property
    def change(self) -> int | None:
        return None if self.start is None or self.end is None else self.end - self.start


@dataclass(frozen=True)
class VulnReport:
    rows: list[SeverityRow]
    series: list[Series]
    plugins: list[dict[str, object]]
    hosts: list[dict[str, object]]
    days: int
    """Tage im Zeitraum, für die es einen Stand gibt."""
    age_titles: tuple[str, ...] = AGE_TITLES
    history_hidden: bool = False
    """Seit 4.7.0: Für einen auf Sachgebiete Eingeschränkten fehlen Beginn, Ende, „neu“,
    „geschlossen“ und die Verläufe (``teamscope.OVERALL``); die Zahlen aus den Funden selbst
    bleiben, sie sind nach seinen Sachgebieten gefiltert."""
    note: str = field(default_factory=teamscope.overall_note)
    team: str = ""

    @property
    def total(self) -> SeverityRow:
        def add(name: str) -> int | None:
            values = [getattr(row, name) for row in self.rows]
            return None if any(value is None for value in values) else sum(values)

        return SeverityRow(
            -1,
            "Alle",
            add("start"),
            add("end"),
            add("new") or 0,
            add("closed") or 0,
            add("found") or 0,
            add("fixed") or 0,
            add("unchanged") or 0,
            tuple(sum(row.ages[at] for row in self.rows) for at in range(4)),
        )


def build(database: Database, period: Period, team: str = "") -> VulnReport:
    """``team``: was jemand sähe, der nur dieses Team sehen darf; leer = alles, was der
    Benutzer sehen darf."""
    if team:
        with teamscope.restricted((team,)):
            return replace(build(database, period), team=team)
    a, b = period.first.isoformat(), period.last.isoformat()
    after = (period.last + timedelta(days=1)).isoformat()
    hidden = teamscope.overall_hidden()
    with database.connect() as conn:
        days = (
            []
            if hidden
            else [
                row["day"]
                for row in conn.execute(
                    "SELECT DISTINCT day FROM vuln_daily WHERE day BETWEEN ? AND ? ORDER BY day",
                    (a, b),
                )
            ]
        )

        def state(day: str | None) -> dict[int, int]:
            if day is None:
                return {}
            return {
                row["severity"]: row["n"]
                for row in conn.execute(
                    "SELECT severity, SUM(open_count) AS n FROM vuln_daily WHERE day = ?"
                    " GROUP BY severity",
                    (day,),
                )
            }

        start, end = state(days[0] if days else None), state(days[-1] if days else None)
        moved = {
            row["severity"]: (row["new"] or 0, row["closed"] or 0)
            for row in conn.execute(
                "SELECT severity, SUM(new_count) AS new, SUM(closed_count) AS closed"
                " FROM vuln_changes WHERE day BETWEEN ? AND ? GROUP BY severity",
                (a, b),
            )
            if not hidden
        }

        def counted(column: str, extra: str = "") -> dict[int, int]:
            return {
                row["severity"]: row["n"]
                for row in conn.execute(
                    f"SELECT severity, COUNT(*) AS n FROM vuln_findings"  # noqa: S608
                    f" WHERE {column} >= ? AND {column} < ?{extra} GROUP BY severity",
                    (a, after),
                )
            }

        found = counted("first_seen")
        fixed = counted("fixed_at", " AND state = 'fixed'")
        end_day = period.last + timedelta(days=1)
        young, old = ((end_day - timedelta(days=days)).isoformat() for days in AGE_DAYS)
        kept = {
            row["severity"]: (
                row["unchanged"] or 0,
                (row["a"] or 0, row["b"] or 0, row["c"] or 0, row["unknown"] or 0),
            )
            for row in conn.execute(
                "SELECT severity, SUM(first_seen < ?) AS unchanged,"
                " SUM(first_seen >= ?) AS a, SUM(first_seen < ? AND first_seen >= ?) AS b,"
                " SUM(first_seen < ?) AS c, SUM(first_seen IS NULL) AS unknown"
                " FROM vuln_findings WHERE (first_seen IS NULL OR first_seen < ?)"
                " AND (state = 'open' OR (state = 'fixed' AND fixed_at >= ?))"
                " GROUP BY severity",
                (a, young, young, old, old, after, after),
            )
        }
        rows = [
            SeverityRow(
                severity,
                SEVERITY_TITLES[severity],
                start.get(severity, 0) if days else None,
                end.get(severity, 0) if days else None,
                moved.get(severity, (0, 0))[0],
                moved.get(severity, (0, 0))[1],
                found.get(severity, 0),
                fixed.get(severity, 0),
                *kept.get(severity, (0, (0, 0, 0, 0))),
            )
            for severity in SEVERITIES
        ]
        series = [
            made
            for made in (
                make_series(
                    "Kritisch und hoch",
                    conn.execute(
                        "SELECT day, SUM(open_count) AS value FROM vuln_daily"
                        " WHERE day BETWEEN ? AND ? AND severity >= 3"
                        " GROUP BY day ORDER BY day",
                        (a, b),
                    ).fetchall(),
                    good=DOWN,
                ),
                make_series(
                    "Alle offenen Funde",
                    conn.execute(
                        "SELECT day, SUM(open_count) AS value FROM vuln_daily"
                        " WHERE day BETWEEN ? AND ? AND severity >= 1"
                        " GROUP BY day ORDER BY day",
                        (a, b),
                    ).fetchall(),
                    good=DOWN,
                ),
            )
            if made is not None and not hidden
        ]
        plugins = [
            {**dict(row), "severity_title": SEVERITY_TITLES.get(row["severity"], "")}
            for row in conn.execute(
                "SELECT p.plugin_id, p.name, p.cve, MAX(f.severity) AS severity,"
                " COUNT(DISTINCT f.host_id) AS hosts FROM vuln_findings f"
                " JOIN vuln_plugins p ON p.plugin_id = f.plugin_id"
                " WHERE f.state = 'open' AND f.severity >= 3 AND f.accepted = 0"
                " GROUP BY p.plugin_id, p.name, p.cve"
                " ORDER BY severity DESC, hosts DESC, p.name COLLATE NOCASE LIMIT ?",
                (TOP,),
            )
        ]
        hosts = [
            dict(row)
            for row in conn.execute(
                "SELECT h.id,"
                " COALESCE(NULLIF(h.name, ''), NULLIF(h.dns_name, ''), h.ip) AS name,"
                " SUM(f.severity = 4) AS critical, SUM(f.severity = 3) AS high"
                " FROM vuln_findings f JOIN vuln_hosts h ON h.id = f.host_id"
                " WHERE f.state = 'open' AND f.severity >= 3 AND f.accepted = 0"
                " GROUP BY h.id ORDER BY critical DESC, high DESC, name COLLATE NOCASE LIMIT ?",
                (TOP,),
            )
        ]
    return VulnReport(rows, series, plugins, hosts, len(days), history_hidden=hidden)
