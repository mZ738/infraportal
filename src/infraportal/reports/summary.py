"""Management-Summary (seit 3.68.0): je Bereich eine Ampel, der Trend und Sätze nach Regeln.

Eine Seite für die Leitung mit Ampeln je Bereich, Trend und
Sätzen, die aus festen Regeln entstehen, kein KI-Text. Dazu ein Abo je Person (wöchentlich oder
monatlich) mit PDF (``pdf.py``) und Link; der Versand liegt bei den Benachrichtigungen.

Wie die Übersicht liest die Seite nur, was das Portal gespeichert hat, und zeigt nur Bereiche,
deren Anwendung der Benutzer öffnen darf. Der Filter „Sachgebiet“ grenzt ein, was einem
Sachgebiet gehört; Eingeschränkte sehen ohnehin nur ihre Sachgebiete (``teamscope``).

Die Grenzen der Ampeln sind Setzungen, keine Messungen. Sie stehen hier als Konstanten und auf
der Seite unter „So wird bewertet“.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from .. import teamscope
from ..config import (
    CERTIFICATES_APP,
    FIREWALL_APP,
    MONITORING_APP,
    SYSTEMS_APP,
    TICKETBOARD_APP,
    VULNERABILITIES_APP,
)
from ..db import Database
from ..team_term import TERM
from .overview import ARROWS, BETTER, DOWN, SAME, UP, WORSE, Trend, de, make_series, percent
from .period import MONTH, Period

OK, WATCH, ACT, NONE = "ok", "beobachten", "handeln", "ohne"
LIGHT_TITLES = {OK: "In Ordnung", WATCH: "Beobachten", ACT: "Handeln", NONE: "Keine Daten"}
LIGHT_SYMBOLS = {OK: "✓", WATCH: "!", ACT: "✕", NONE: "?"}
_RANK = {NONE: 0, OK: 1, WATCH: 2, ACT: 3}

MATURITY_GOOD = 90
MATURITY_FAIR = 70
"""Wie ``systems.maturity.GOOD``/``FAIR`` (ein Test hält beide gleich); Berichte dürfen die
Anwendung Server / Systeme nicht importieren (Importgrenzen)."""
AVAILABILITY_GOOD = 99.9
AVAILABILITY_FAIR = 99.0
CERTIFICATE_SOON_DAYS = 30
HIGH, CRITICAL = 3, 4
"""Schweregrade wie im Security Center."""

RULES = (
    (
        VULNERABILITIES_APP,
        "Schwachstellen",
        "Handeln bei einem offenen kritischen Fund, Beobachten bei einem offenen hohen. Akzeptierte"
        " Funde zählen nicht.",
    ),
    (
        CERTIFICATES_APP,
        "Zertifikate",
        "Handeln bei einem abgelaufenen Zertifikat im Inventar, Beobachten, wenn eines in den"
        f" {CERTIFICATE_SOON_DAYS} Tagen nach dem Zeitraum abläuft.",
    ),
    (
        MONITORING_APP,
        "Verfügbarkeit",
        f"In Ordnung ab {de(AVAILABILITY_GOOD)} %, Beobachten ab {de(AVAILABILITY_FAIR)} %,"
        " darunter Handeln; alle Server zusammen, ohne Wartungszeiten.",
    ),
    (
        SYSTEMS_APP,
        "Reifegrad",
        f"In Ordnung ab {MATURITY_GOOD} % im Durchschnitt, Beobachten ab {MATURITY_FAIR} %,"
        " darunter Handeln.",
    ),
    (
        TICKETBOARD_APP,
        "Tickets",
        "Handeln bei einem Ticket mit überschrittenem Termin, Beobachten bei einem"
        " liegengebliebenen.",
    ),
    (
        FIREWALL_APP,
        "Firewall",
        "Beobachten, solange die Portprüfung einen Port einer Regel geschlossen findet oder nicht"
        " prüfen konnte.",
    ),
)


@dataclass(frozen=True)
class Area:
    app: str
    title: str
    href: str
    light: str
    value: str = ""
    """Die eine Zahl des Bereichs, z. B. „99,95 %“; leer, wenn es keine gibt."""
    sentences: tuple[str, ...] = ()
    trend: Trend | None = None
    unit: str = ""
    """Was die Zahl zählt, z. B. „abgelaufen“; eine nackte „0“ neben „In Ordnung“ liest sich
    sonst wie eine Note."""

    @property
    def light_title(self) -> str:
        return LIGHT_TITLES[self.light]

    @property
    def symbol(self) -> str:
        return LIGHT_SYMBOLS[self.light]

    @property
    def figure(self) -> str:
        """Zahl mit Bezeichnung, so wie Seite, PDF und Nachricht sie zeigen."""
        return f"{self.value} {self.unit}".strip() if self.value else ""


@dataclass(frozen=True)
class Summary:
    period: Period
    team: str
    areas: tuple[Area, ...]
    notes: tuple[str, ...] = ()
    """Hinweise zur Seite, z. B. welche Bereiche es mit Sachgebiet nicht gibt."""

    @property
    def light(self) -> str:
        return max((area.light for area in self.areas), key=_RANK.__getitem__, default=NONE)

    @property
    def light_title(self) -> str:
        return LIGHT_TITLES[self.light]

    @property
    def symbol(self) -> str:
        return LIGHT_SYMBOLS[self.light]

    @property
    def headline(self) -> str:
        """Ein Satz über alle Bereiche, z. B. „1 Bereich zum Handeln, 4 in Ordnung.“"""
        count = {key: sum(area.light == key for area in self.areas) for key in LIGHT_TITLES}
        parts = []
        if count[ACT]:
            parts.append(f"{count[ACT]} {'Bereich' if count[ACT] == 1 else 'Bereiche'} zum Handeln")
        if count[WATCH]:
            parts.append(f"{count[WATCH]} zum Beobachten")
        if count[OK]:
            parts.append(f"{count[OK]} in Ordnung")
        if count[NONE]:
            parts.append(f"{count[NONE]} ohne Daten")
        return (", ".join(parts) + ".") if parts else "Keine Bereiche."


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def previous(period: Period) -> tuple[str, str]:
    """Erster und letzter Tag des Zeitraums davor, gleicher Art (für die Verfügbarkeit)."""
    if period.kind == MONTH:
        last = period.first - timedelta(days=1)
        return last.replace(day=1).isoformat(), last.isoformat()
    return (period.first - timedelta(days=7)).isoformat(), (
        period.first - timedelta(days=1)
    ).isoformat()


def build(
    database: Database, period: Period, allowed: dict[str, tuple[str, str]], team: str = ""
) -> Summary:
    """``allowed``: je Anwendung, die der Benutzer öffnen darf, (Titel, Adresse). ``team``: nur
    Einträge dieses Sachgebiets; leer = alle, die der Benutzer sehen darf."""
    team = " ".join(team.split())
    a, b = period.first.isoformat(), period.last.isoformat()
    after = (period.last + timedelta(days=1)).isoformat()
    areas: list[Area] = []
    notes: list[str] = []
    without_team: list[str] = []
    # Seit 4.7.0: Verläufe über alle Sachgebiete bekommt ein Eingeschränkter nicht, so wie
    # der Filter „Sachgebiet“ sie schon immer weglässt.
    hidden = teamscope.overall_hidden()

    with database.connect() as conn:

        def one(query: str, *params: object) -> int:
            row = conn.execute(query, params).fetchone()
            return int(row[0] or 0) if row else 0

        systems = " AND system_id IN (SELECT system_id FROM servers WHERE team = ?)" if team else ""
        team_args: tuple[str, ...] = (team,) if team else ()

        def vulnerabilities(title: str, href: str) -> Area:
            # Am Ende offen: schon gesehen und heute offen oder erst danach behoben, wie im
            # Schwachstellenbericht.
            rows = conn.execute(
                "SELECT f.severity, COUNT(*) AS n FROM vuln_findings f"  # noqa: S608 - nur feste Bruchstücke, Werte als Parameter
                " JOIN vuln_hosts h ON h.id = f.host_id"
                " WHERE f.severity >= ? AND f.accepted = 0 AND COALESCE(f.first_seen, '') < ?"
                " AND (f.state = 'open' OR (f.state = 'fixed' AND f.fixed_at >= ?))"
                + (
                    " AND h.system_id IN (SELECT system_id FROM servers WHERE team = ?)"
                    if team
                    else ""
                )
                + " GROUP BY f.severity",
                (HIGH, after, after, *team_args),
            ).fetchall()
            by = {int(row["severity"]): int(row["n"]) for row in rows}
            critical = sum(n for severity, n in by.items() if severity >= CRITICAL)
            high = by.get(HIGH, 0)
            light = ACT if critical else WATCH if high else OK
            sentences = [
                f"{_plural(critical, 'kritischer Fund', 'kritische Funde')} und"
                f" {_plural(high, 'hoher', 'hohe')} offen {period.end_noun}."
                if critical or high
                else f"Kein kritischer oder hoher Fund offen {period.end_noun}."
            ]
            trend = None
            if not team and not hidden:
                series = make_series(
                    "Offene Funde, kritisch und hoch",
                    conn.execute(
                        "SELECT day, SUM(open_count) AS value FROM vuln_daily"
                        " WHERE day BETWEEN ? AND ? AND severity >= ? GROUP BY day ORDER BY day",
                        (a, b, HIGH),
                    ).fetchall(),
                    good=DOWN,
                )
                trend = series.trend(period.start_noun) if series is not None else None
                if trend is not None:
                    sentences.append(f"Laut Tagesstand {trend.text}.")
            return Area(
                VULNERABILITIES_APP,
                title,
                href,
                light,
                de(critical + high),
                tuple(sentences),
                trend,
                unit="kritisch/hoch",
            )

        def certificates(title: str, href: str) -> Area:
            soon = (period.last + timedelta(days=1 + CERTIFICATE_SOON_DAYS)).isoformat()
            live = "SELECT COUNT(*) FROM certificates WHERE archived = 0" + (  # noqa: S608
                " AND team = ?" if team else ""
            )
            total = one(live, *team_args)
            if not total:
                return Area(
                    CERTIFICATES_APP, title, href, NONE, "", ("Kein Zertifikat im Inventar.",)
                )
            expired = one(live + " AND not_after < ?", *team_args, after)
            coming = one(live + " AND not_after >= ? AND not_after < ?", *team_args, after, soon)
            light = ACT if expired else WATCH if coming else OK
            sentences = [
                f"{_plural(expired, 'Zertifikat ist', 'Zertifikate sind')} abgelaufen"
                f" {period.end_noun}."
                if expired
                else f"Keines der {total} Zertifikate ist abgelaufen.",
                f"{_plural(coming, 'läuft', 'laufen')} in den {CERTIFICATE_SOON_DAYS} Tagen danach"
                " ab."
                if coming
                else f"Keines läuft in den {CERTIFICATE_SOON_DAYS} Tagen danach ab.",
            ]
            return Area(
                CERTIFICATES_APP,
                title,
                href,
                light,
                de(expired),
                tuple(sentences),
                unit="abgelaufen",
            )

        def availability(title: str, href: str) -> Area:
            def share(first: str, last: str) -> tuple[float | None, int]:
                row = conn.execute(
                    "SELECT SUM(samples) AS samples, SUM(up) AS up,"  # noqa: S608 - nur feste Bruchstücke, Werte als Parameter
                    " COUNT(DISTINCT system_id) AS n FROM availability_daily"
                    " WHERE day BETWEEN ? AND ?" + systems,
                    (first, last, *team_args),
                ).fetchone()
                if row is None or not row["samples"]:
                    return None, 0
                return 100 * row["up"] / row["samples"], int(row["n"])

            now, servers = share(a, b)
            if now is None:
                return Area(
                    MONITORING_APP, title, href, NONE, "", ("Keine Messwerte im Zeitraum.",)
                )
            light = OK if now >= AVAILABILITY_GOOD else WATCH if now >= AVAILABILITY_FAIR else ACT
            sentences = [
                f"{percent(now)} über {_plural(servers, 'Server', 'Server')}, ohne Wartungszeiten."
            ]
            before, _ = share(*previous(period))
            trend = None
            if before is not None:
                delta = round(now - before, 2)
                earlier = "im Vormonat" if period.kind == MONTH else "in der Vorwoche"
                if not delta:
                    trend = Trend(SAME, ARROWS[SAME], f"wie {earlier}")
                else:
                    rising = delta > 0
                    trend = Trend(
                        BETTER if rising else WORSE,
                        ARROWS[UP if rising else DOWN],
                        f"{'höher' if rising else 'niedriger'} als {earlier} ({percent(before)})",
                    )
                sentences.append(f"Das ist {trend.text}.")
            worst = conn.execute(
                "SELECT s.name, 100.0 * SUM(a.up) / SUM(a.samples) AS percent"  # noqa: S608 - nur feste Bruchstücke, Werte als Parameter
                " FROM availability_daily a JOIN systems s ON s.id = a.system_id"
                " WHERE a.day BETWEEN ? AND ?"
                + (
                    " AND a.system_id IN (SELECT system_id FROM servers WHERE team = ?)"
                    if team
                    else ""
                )
                + " GROUP BY a.system_id, s.name HAVING SUM(a.samples) > 0"
                " ORDER BY percent, s.name LIMIT 1",
                (a, b, *team_args),
            ).fetchone()
            if worst is not None and worst["percent"] < 100:
                sentences.append(
                    f"Am niedrigsten: {worst['name']} mit {percent(worst['percent'])}."
                )
            return Area(
                MONITORING_APP,
                title,
                href,
                light,
                percent(now),
                tuple(sentences),
                trend,
                unit="verfügbar",
            )

        def maturity(title: str, href: str) -> Area | None:
            if team or hidden:
                without_team.append(title)
                return None
            series = make_series(
                "Durchschnittlicher Reifegrad",
                conn.execute(
                    "SELECT day, average AS value FROM maturity_daily"
                    " WHERE day BETWEEN ? AND ? AND average IS NOT NULL ORDER BY day",
                    (a, b),
                ).fetchall(),
                " %",
                UP,
            )
            if series is None:
                return Area(SYSTEMS_APP, title, href, NONE, "", ("Kein Reifegrad festgehalten.",))
            row = conn.execute(
                "SELECT weak FROM maturity_daily WHERE day BETWEEN ? AND ?"
                " ORDER BY day DESC LIMIT 1",
                (a, b),
            ).fetchone()
            value = series.last
            light = OK if value >= MATURITY_GOOD else WATCH if value >= MATURITY_FAIR else ACT
            sentences = [f"Durchschnitt {de(value)} % {period.end_noun}."]
            weak = int(row["weak"]) if row is not None else 0
            if weak:
                sentences.append(
                    f"{_plural(weak, 'Server ist', 'Server sind')} schwach"
                    f" (unter {MATURITY_FAIR} %)."
                )
            trend = series.trend(period.start_noun)
            if trend is not None:
                text = trend.text
                sentences.append(
                    f"Das sind {text}." if trend.kind != SAME else f"{text[:1].upper()}{text[1:]}."
                )
            return Area(
                SYSTEMS_APP,
                title,
                href,
                light,
                f"{de(value)} %",
                tuple(sentences),
                trend,
                unit="im Durchschnitt",
            )

        def tickets(title: str, href: str) -> Area | None:
            if team:
                without_team.append(title)
                return None
            series = make_series(
                "Liegengebliebene Tickets",
                conn.execute(
                    "SELECT day, SUM(stale) AS value FROM board_counts WHERE day BETWEEN ? AND ?"
                    " GROUP BY day ORDER BY day",
                    (a, b),
                ).fetchall(),
                good=DOWN,
            )
            if series is None:
                return Area(TICKETBOARD_APP, title, href, NONE, "", ("Kein Stand der Tickets.",))
            row = conn.execute(
                "SELECT SUM(due_passed) AS due FROM board_counts WHERE day ="
                " (SELECT MAX(day) FROM board_counts WHERE day BETWEEN ? AND ?)",
                (a, b),
            ).fetchone()
            due = int(row["due"] or 0) if row is not None else 0
            stale = int(series.last)
            light = ACT if due else WATCH if stale else OK
            sentences = [
                f"{_plural(due, 'Ticket hat', 'Tickets haben')} den Termin überschritten."
                if due
                else "Kein Ticket hat den Termin überschritten.",
                f"{_plural(stale, 'Ticket ist', 'Tickets sind')} liegengeblieben."
                if stale
                else "Kein Ticket ist liegengeblieben.",
            ]
            trend = series.trend(period.start_noun)
            if trend is not None and trend.kind != SAME:
                sentences.append(f"Liegengeblieben: {trend.text}.")
            return Area(
                TICKETBOARD_APP,
                title,
                href,
                light,
                de(stale),
                tuple(sentences),
                trend,
                unit="liegengeblieben",
            )

        def firewall(title: str, href: str) -> Area:
            rows = conn.execute(
                "SELECT c.result, COUNT(*) AS n FROM firewall_rule_checks c"  # noqa: S608 - nur feste Bruchstücke, Werte als Parameter
                " JOIN firewall_rules r ON r.id = c.rule_id JOIN servers s ON s.id = r.server_id"
                + (" WHERE s.team = ?" if team else "")
                + " GROUP BY c.result",
                team_args,
            ).fetchall()
            by = {row["result"]: int(row["n"]) for row in rows}
            if not by:
                return Area(
                    FIREWALL_APP, title, href, NONE, "", ("Noch keine Portprüfung gespeichert.",)
                )
            closed, failed = by.get("closed", 0), by.get("error", 0)
            light = WATCH if closed or failed else OK
            sentences = []
            if closed:
                sentences.append(
                    f"Bei {_plural(closed, 'Regel', 'Regeln')} ist ein Port geschlossen."
                )
            if failed:
                sentences.append(
                    f"{_plural(failed, 'Regel ließ', 'Regeln ließen')} sich nicht prüfen."
                )
            if not sentences:
                sentences.append("Alle geprüften Regeln sind offen.")
            sentences.append("Stand der letzten Prüfung, nicht des Zeitraums.")
            return Area(
                FIREWALL_APP,
                title,
                href,
                light,
                de(closed),
                tuple(sentences),
                unit=("Regel" if closed == 1 else "Regeln") + " mit geschlossenem Port",
            )

        builders: dict[str, Callable[[str, str], Area | None]] = {
            VULNERABILITIES_APP: vulnerabilities,
            CERTIFICATES_APP: certificates,
            MONITORING_APP: availability,
            SYSTEMS_APP: maturity,
            TICKETBOARD_APP: tickets,
            FIREWALL_APP: firewall,
        }
        for app, rule_title, _ in RULES:
            if app not in allowed:
                continue
            found = builders[app](rule_title, allowed[app][1])
            if found is not None:
                areas.append(found)
    if without_team:
        notes.append(
            f"Ohne {TERM.one} gibt es {' und '.join(without_team)}: Die Verläufe hält das Portal"
            " für alle zusammen fest."
        )
    if hidden and VULNERABILITIES_APP in allowed:
        notes.append(f"Schwachstellen ohne Trend: {teamscope.overall_note()}")
    return Summary(period, team, tuple(areas), tuple(notes))


def team_choices(database: Database) -> list[str]:
    """Sachgebiete, nach denen sich filtern lässt: die der Server und der Zertifikate, die der
    Benutzer sehen darf."""
    with database.connect() as conn:
        try:
            rows = conn.execute(
                "SELECT team FROM servers WHERE team != '' UNION"
                " SELECT team FROM certificates WHERE team != ''"
            ).fetchall()
        except sqlite3.OperationalError:
            return []
    return sorted({row["team"] for row in rows}, key=str.casefold)
