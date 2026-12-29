"""Übersicht der Berichte: das Wichtigste oben, darunter die Zahlen je Anwendung.

Seit 3.27.0 als Seite des Portals, seit 3.30.0 eine eigene Anwendung. Es gibt
einen Monatsbericht, dazu ein Wochenbericht, beides als PDF speicherbar (über das
Drucklayout der Seite). Der Bericht liest nur, was das Portal gespeichert hat. Jeder sieht nur
die Abschnitte der Anwendungen, die er öffnen darf. Personen kommen nicht vor.

Seit 3.30.0 steht
jede Anwendung genau einmal da: mit Verlauf oben als große Kennzahl mit Wertung („Besser“,
„Schlechter“) und ihren übrigen Zahlen in derselben Kachel, ohne Verlauf darunter als Karte.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from .. import teamscope
from ..config import (
    AD_APP,
    ADWATCH_APP,
    CERTIFICATES_APP,
    FIREWALL_APP,
    MONITORING_APP,
    SYSTEMS_APP,
    TICKETBOARD_APP,
    TICKETS_APP,
    VULNERABILITIES_APP,
)
from ..db import Database
from ..team_term import TERM
from ..ticketboard.state_view import period_projects
from ..ticketboard.states import StateRepository
from . import stock
from .kinds import KINDS, TICKETS, VULN
from .period import Period

SPARK_WIDTH, SPARK_HEIGHT, SPARK_PAD = 280, 56, 5
MINUS = chr(0x2212)
UP, DOWN = "up", "down"
BETTER, WORSE, SAME = "better", "worse", "same"
SHOWN_BIG = {
    SYSTEMS_APP: "Reifegrad ",
    VULNERABILITIES_APP: "Kritisch und hoch ",
    MONITORING_APP: "Verfügbarkeit",
    TICKETBOARD_APP: "Liegengeblieben ",
}
"""Je Anwendung mit Kennzahl oben: Anfang der Zeile, die dieselbe Zahl noch einmal nennt."""
TREND_TITLES = {BETTER: "Besser", WORSE: "Schlechter", SAME: "Unverändert"}
ARROWS = {UP: chr(0x2197), DOWN: chr(0x2198), SAME: chr(0x2192)}


def de(value: float) -> str:
    """Zahl wie im Deutschen geschrieben: ohne unnötige Nullen, mit Komma."""
    return f"{value:g}".replace(".", ",")


@dataclass(frozen=True)
class Figure:
    label: str
    value: str
    note: str = ""


@dataclass(frozen=True)
class Trend:
    """Veränderung vom ersten zum letzten Tag mit einem Stand, in Worten und mit Wertung."""

    kind: str
    """BETTER, WORSE, SAME oder leer (ohne Wertung)."""
    arrow: str
    text: str
    """Zum Beispiel „9 weniger als zu Monatsbeginn“."""

    @property
    def title(self) -> str:
        return TREND_TITLES.get(self.kind, "")


@dataclass(frozen=True)
class Series:
    """Ein Verlauf im Zeitraum: Werte je Tag und ihre Linie im Kasten SPARK_WIDTH mal
    SPARK_HEIGHT."""

    label: str
    days: tuple[date, ...]
    values: tuple[float, ...]
    unit: str = ""
    good: str = ""
    """UP: mehr ist besser; DOWN: weniger ist besser; leer: ohne Wertung."""

    @property
    def drawable(self) -> bool:
        return len(self.values) >= 2

    @property
    def first(self) -> float:
        return self.values[0]

    @property
    def last(self) -> float:
        return self.values[-1]

    @property
    def low(self) -> float:
        return min(self.values)

    @property
    def high(self) -> float:
        """Die Linie füllt ihren Kasten zwischen niedrigstem und höchstem Wert; sie beginnt nicht
        bei null. Die Seite nennt deshalb beide Werte."""
        return max(self.values)

    @property
    def change(self) -> str:
        """Vorzeichen und Betrag vom ersten zum letzten Wert, oder „unverändert“."""
        delta = self.last - self.first
        if not delta:
            return "unverändert"
        return f"{'+' if delta > 0 else MINUS}{de(abs(delta))}"

    def trend(self, start_noun: str) -> Trend | None:
        """Die Veränderung in Worten; None, solange es nur einen Tag mit einem Stand gibt."""
        if not self.drawable:
            return None
        delta = round(self.last - self.first, 2)
        if not delta:
            return Trend(SAME if self.good else "", ARROWS[SAME], f"wie {start_noun}")
        rising = delta > 0
        amount = de(abs(delta))
        if self.unit.strip() == "%":
            noun = "Punkt" if abs(delta) == 1 else "Punkte"
            words = f"{amount} {noun} {'höher' if rising else 'niedriger'}"
        else:
            words = f"{amount} {'mehr' if rising else 'weniger'}"
        kind = "" if not self.good else BETTER if rising == (self.good == UP) else WORSE
        return Trend(kind, ARROWS[UP if rising else DOWN], f"{words} als {start_noun}")

    def _xy(self) -> list[tuple[float, float]]:
        low, high = min(self.values), max(self.values)
        span = (high - low) or 1
        width = SPARK_WIDTH - 2 * SPARK_PAD
        height = SPARK_HEIGHT - 2 * SPARK_PAD
        step = width / max(len(self.values) - 1, 1)
        return [
            (SPARK_PAD + index * step, SPARK_PAD + height * (1 - (value - low) / span))
            for index, value in enumerate(self.values)
        ]

    @property
    def points(self) -> str:
        return " ".join(f"{x:.1f},{y:.1f}" for x, y in self._xy())

    @property
    def area(self) -> str:
        """Die Fläche unter der Linie bis zum unteren Rand des Kastens."""
        right, bottom = SPARK_WIDTH - SPARK_PAD, SPARK_HEIGHT
        return f"{SPARK_PAD:.1f},{bottom} {self.points} {right:.1f},{bottom}"

    @property
    def end(self) -> tuple[str, str]:
        x, y = self.points.rsplit(" ", 1)[-1].split(",")
        return x, y

    @property
    def marks(self) -> list[tuple[str, str, str]]:
        """Je Tag ein Streifen über die ganze Höhe (linker Rand, Breite) mit Datum und Wert: Der
        Browser zeigt ihn als Hinweis, wenn die Maus darüber steht."""
        xy = self._xy()
        step = (SPARK_WIDTH - 2 * SPARK_PAD) / max(len(xy) - 1, 1)
        return [
            (
                f"{max(x - step / 2, 0):.1f}",
                f"{step:.1f}",
                f"{day.strftime('%d.%m.')}: {de(value)}{self.unit}",
            )
            for (x, _), day, value in zip(xy, self.days, self.values, strict=True)
        ]


@dataclass(frozen=True)
class Highlight:
    """Eine Kennzahl ganz oben: groß, mit Verlauf und der Veränderung in Worten."""

    app: str
    title: str
    sub: str
    """Was genau gezählt ist, klein unter dem Titel."""
    value: str
    href: str
    link: str
    """Beschriftung des Verweises, z. B. „Zum Schwachstellenbericht“."""
    series: Series | None = None
    trend: Trend | None = None
    note: str = ""
    text: str = ""
    """Satz unter der Zahl, wenn es keine Veränderung zu nennen gibt."""
    figures: tuple[Figure, ...] = ()
    """Die übrigen Zahlen der Anwendung; die große Zahl steht hier nicht noch einmal."""
    more: tuple[str, str] | None = None

    @property
    def sentence(self) -> str:
        return self.trend.text if self.trend is not None else self.text


@dataclass
class Section:
    app: str
    title: str
    href: str
    figures: list[Figure] = field(default_factory=list)
    note: str = ""
    more: tuple[str, str] | None = None
    """(Beschriftung, Adresse) eines ausführlichen Berichts dieser Anwendung."""


@dataclass(frozen=True)
class Overview:
    highlights: list[Highlight]
    sections: list[Section]
    notes: tuple[str, ...] = ()
    """Hinweise zur Seite: Bestandszahlen von heute, was es mit Teamfilter nicht gibt."""
    team: str = ""


def make_series(
    label: str, rows: list[sqlite3.Row], unit: str = "", good: str = ""
) -> Series | None:
    if not rows:
        return None
    return Series(
        label,
        tuple(date.fromisoformat(row["day"]) for row in rows),
        tuple(float(row["value"]) for row in rows),
        unit,
        good,
    )


def number(value: float) -> str:
    return f"{value:g}"


def percent(value: float) -> str:
    return "100 %" if value >= 100 else f"{value:.2f} %".replace(".", ",")


def build(
    database: Database, period: Period, allowed: dict[str, tuple[str, str]], team: str = ""
) -> Overview:
    """``allowed``: je Anwendung, die der Benutzer öffnen darf, (Titel, Adresse). ``team``: was
    jemand sähe, der nur dieses Team sehen darf; leer = alles, was der Benutzer sehen darf."""
    if not team:
        return _build(database, period, allowed)
    # Tickets haben kein Team; mit Filter ständen hier die Zahlen aller.
    without = [allowed[app][0] for app in (TICKETBOARD_APP, TICKETS_APP) if app in allowed]
    chosen = {
        app: entry for app, entry in allowed.items() if app not in (TICKETBOARD_APP, TICKETS_APP)
    }
    with teamscope.restricted((team,)):
        found = _build(database, period, chosen, team)
    if not without:
        return found
    note = f"Ohne {TERM.one} gibt es {' und '.join(without)}: Tickets haben kein {TERM.one}."
    return replace(found, notes=(*found.notes, note))


def _build(
    database: Database, period: Period, allowed: dict[str, tuple[str, str]], team: str = ""
) -> Overview:
    a, b = period.first.isoformat(), period.last.isoformat()
    # Zeitstempel der Tabellen sind UTC-Text; der Vergleich über den Tagesanfang genügt hier.
    after = (period.last + timedelta(days=1)).isoformat()
    at_end, at_start, within = period.end_noun, period.start_noun, period.noun
    sections: list[Section] = []
    highlights: list[Highlight] = []
    # Seit 4.7.0: keine Verläufe über alle Sachgebiete für Eingeschränkte.
    hidden = teamscope.overall_hidden()
    held = stock.at(database, period)

    def section(app: str) -> Section | None:
        if app not in allowed:
            return None
        found = Section(app, *allowed[app])
        sections.append(found)
        return found

    def highlight(
        s: Section,
        title: str,
        sub: str,
        value: str,
        series: Series | None,
        note: str = "",
        **link: str,
    ) -> None:
        highlights.append(
            Highlight(
                s.app,
                title,
                sub,
                value,
                link.get("href", s.href),
                link.get("link", f"Zu {s.title}"),
                series,
                series.trend(at_start) if series is not None else None,
                note,
            )
        )

    with database.connect() as conn:

        def one(query: str, *params: object) -> int:
            row = conn.execute(query, params).fetchone()
            return int(row[0] or 0) if row else 0

        def created(table: str, column: str = "created_at", where: str = "") -> int:
            return one(
                f"SELECT COUNT(*) FROM {table} WHERE {column} >= ? AND {column} < ?{where}",  # noqa: S608
                a,
                after,
            )

        if (s := section(SYSTEMS_APP)) is not None:
            s.figures.append(Figure("Server im Portal", str(held[stock.SYSTEMS]), held.label))
            # Je Team hält der Bestand des Tages den Reifegrad fest, über alle maturity_daily.
            rows = (
                stock.maturity_days(database, period)
                if hidden
                else conn.execute(
                    "SELECT day, average AS value, good, fair, weak FROM maturity_daily"
                    " WHERE day BETWEEN ? AND ? AND average IS NOT NULL ORDER BY day",
                    (a, b),
                ).fetchall()
            )
            maturity = make_series("Durchschnittlicher Reifegrad", rows, " %", UP)
            if maturity is not None:
                row = rows[-1]
                levels = f"{row['good']} gut, {row['fair']} mittel, {row['weak']} schwach"
                s.figures.append(
                    Figure(f"Reifegrad {at_end}", f"{number(maturity.last)} %", levels)
                )
                highlight(
                    s,
                    "Reifegrad",
                    "Durchschnitt aller Server",
                    f"{de(maturity.last)} %",
                    maturity,
                    levels,
                )
            else:
                s.note = "Für diesen Zeitraum ist kein Reifegrad festgehalten."

        if (s := section(VULNERABILITIES_APP)) is not None:
            s.more = (
                "Ausführlicher Schwachstellenbericht",
                KINDS[VULN].href(period, team),
            )
            high, new, closed = None, 0, 0
            if not hidden:
                rows = conn.execute(
                    "SELECT day, SUM(open_count) AS value FROM vuln_daily"
                    " WHERE day BETWEEN ? AND ? AND severity >= 3 GROUP BY day ORDER BY day",
                    (a, b),
                ).fetchall()
                high = make_series("Offene Funde, kritisch und hoch", rows, good=DOWN)
                new = one("SELECT SUM(new_count) FROM vuln_changes WHERE day BETWEEN ? AND ?", a, b)
                closed = one(
                    "SELECT SUM(closed_count) FROM vuln_changes WHERE day BETWEEN ? AND ?", a, b
                )
            if high is not None:
                s.figures.append(
                    Figure(
                        f"Kritisch und hoch {at_end}",
                        number(high.last),
                        f"{at_start} {number(high.first)}",
                    )
                )
                highlight(
                    s,
                    "Schwachstellen",
                    "offen, kritisch und hoch",
                    de(high.last),
                    high,
                    href=s.more[1],
                    link="Zum Schwachstellenbericht",
                )
            if high is not None or hidden:
                # Seit 3.31.0: schon vor dem Zeitraum gesehen und am Ende noch offen (heute offen
                # oder erst danach behoben), wie im Schwachstellenbericht.
                kept = one(
                    "SELECT COUNT(*) FROM vuln_findings WHERE severity >= 3 AND accepted = 0"
                    " AND first_seen < ?"
                    " AND (state = 'open' OR (state = 'fixed' AND fixed_at >= ?))",
                    a,
                    (period.last + timedelta(days=1)).isoformat(),
                )
                s.figures.append(
                    Figure(
                        "Unverändert offen",
                        number(kept),
                        f"schon {at_start.replace('zu ', 'vor ', 1)} gesehen",
                    )
                )
            if hidden:
                s.note = f"Stand und Verlauf im Zeitraum: {teamscope.overall_note()}"
            elif high is None:
                s.note = "Für diesen Zeitraum gibt es keinen Stand der Schwachstellen."
            if not hidden:
                s.figures.append(Figure("Neu / geschlossen", f"{new} / {closed}", within))

        if (s := section(CERTIFICATES_APP)) is not None:
            s.figures += [
                Figure("Zertifikate im Inventar", str(held[stock.CERTIFICATES]), held.label),
                Figure("Abgelaufen", str(held[stock.CERTIFICATES_EXPIRED]), at_end),
                Figure(
                    f"Laufen in den {stock.SOON_DAYS} Tagen danach ab",
                    str(held[stock.CERTIFICATES_SOON]),
                ),
                Figure("Neu aufgenommen", str(created("certificates")), within),
            ]
            if held.missing:
                s.note = "Abgelaufen und bald ablaufend zählen den heutigen Bestand des Inventars."

        if (s := section(FIREWALL_APP)) is not None:
            s.figures += [
                Figure("Firewall-Regeln", str(held[stock.FIREWALL_RULES]), held.label),
                Figure("Neu angelegt", str(created("firewall_rules")), within),
            ]

        if (s := section(MONITORING_APP)) is not None:
            row = conn.execute(
                "SELECT SUM(samples) AS samples, SUM(up) AS up, COUNT(DISTINCT system_id) AS n"
                " FROM availability_daily WHERE day BETWEEN ? AND ?",
                (a, b),
            ).fetchone()
            if row is not None and row["samples"]:
                total = percent(100 * row["up"] / row["samples"])
                servers = f"über {row['n']} Server, ohne Wartungszeiten"
                s.figures.append(Figure("Verfügbarkeit", total, servers))
                worst = conn.execute(
                    "SELECT s.name, 100.0 * SUM(a.up) / SUM(a.samples) AS percent"
                    " FROM availability_daily a JOIN systems s ON s.id = a.system_id"
                    " WHERE a.day BETWEEN ? AND ? GROUP BY a.system_id, s.name"
                    " HAVING SUM(a.samples) > 0 ORDER BY percent, s.name LIMIT 3",
                    (a, b),
                ).fetchall()
                # Seit 3.30.0 je Server eine Zeile statt einer langen Aufzählung, und nur Server
                # unter 100 %.
                ranks = ("am niedrigsten", "am zweitniedrigsten", "am drittniedrigsten")
                below = [w for w in worst if w["percent"] < 100]
                s.figures += [
                    Figure(w["name"], percent(w["percent"]), rank)
                    for w, rank in zip(below, ranks, strict=False)
                ] or [Figure("Niedrigste Verfügbarkeit", "100 %", "kein Server darunter")]
                # Seit 3.30.0 auch als Linie je Tag; ohne Wertung, weil erster und letzter Tag
                # zufällig sind und die Zahl darüber für den ganzen Zeitraum gilt.
                daily = conn.execute(
                    "SELECT day, ROUND(100.0 * SUM(up) / SUM(samples), 2) AS value"
                    " FROM availability_daily WHERE day BETWEEN ? AND ?"
                    " GROUP BY day HAVING SUM(samples) > 0 ORDER BY day",
                    (a, b),
                ).fetchall()
                available = make_series("Verfügbarkeit je Tag", daily, " %")
                highlights.append(
                    Highlight(
                        s.app,
                        "Verfügbarkeit",
                        "alle Server zusammen",
                        total,
                        s.href,
                        f"Zu {s.title}",
                        available,
                        None,
                        f"{row['n']} Server; die Linie zeigt die einzelnen Tage",
                        f"{within}, ohne Wartungszeiten",
                    )
                )
            else:
                s.note = "Für diesen Zeitraum gibt es keine Messwerte der Verfügbarkeit."

        if (s := section(TICKETBOARD_APP)) is not None:
            rows = conn.execute(
                "SELECT day, SUM(stale) AS value FROM board_counts WHERE day BETWEEN ? AND ?"
                " GROUP BY day ORDER BY day",
                (a, b),
            ).fetchall()
            stale = make_series("Liegengebliebene Tickets", rows, good=DOWN)
            # Seit 3.28.0: Bestand je Status, über alle Projekte zusammengezählt.
            projects, _, _ = period_projects(StateRepository(database), period.first, period.last)
            if projects:
                s.more = ("Ausführlicher Ticketbericht", KINDS[TICKETS].href(period))
            if stale is not None:
                row = conn.execute(
                    "SELECT SUM(due_passed) AS due, SUM(unassigned) AS unassigned"
                    " FROM board_counts WHERE day ="
                    " (SELECT MAX(day) FROM board_counts WHERE day BETWEEN ? AND ?)",
                    (a, b),
                ).fetchone()
                due, unassigned = row["due"] or 0, row["unassigned"] or 0
                s.figures += [
                    Figure(
                        f"Liegengeblieben {at_end}",
                        number(stale.last),
                        f"{at_start} {number(stale.first)}",
                    ),
                    Figure("Termin überschritten", str(due), at_end),
                    Figure("Nicht zugewiesen", str(unassigned), at_end),
                ]
                link = (
                    {"href": s.more[1], "link": "Zum Ticketbericht"} if s.more is not None else {}
                )
                highlight(
                    s,
                    "Tickets",
                    "liegengeblieben",
                    de(stale.last),
                    stale,
                    **link,
                )
            else:
                s.note = "Für diesen Zeitraum gibt es keinen Stand der Tickets."
            if projects:
                opened = [p.open_end for p in projects if p.open_end is not None]
                begun = [p.open_start for p in projects if p.open_start is not None]
                done = [p.done for p in projects if p.done is not None]
                s.figures += [
                    Figure(
                        f"Offene Tickets {at_end}",
                        str(sum(opened)),
                        f"{at_start} {sum(begun)}, {len(projects)} Projekte",
                    ),
                    Figure("Abgeschlossen", str(sum(done)), within),
                ]

        if (s := section(TICKETS_APP)) is not None:
            s.figures.append(
                Figure("Über das Portal angelegte Aufgaben", str(created("ticket_orders")), within)
            )

        if (s := section(AD_APP)) is not None:
            s.figures.append(Figure("Aufträge zu AD-Gruppen", str(created("ad_orders")), within))

        if (s := section(ADWATCH_APP)) is not None:
            added = created("adwatch_changes", "at", " AND kind = 'added'")
            removed = created("adwatch_changes", "at", " AND kind = 'removed'")
            s.figures += [
                Figure("Beobachtete Gruppen", str(held[stock.WATCHED_GROUPS]), held.label),
                Figure("Hinzugekommen / entfernt", f"{added} / {removed}", within),
            ]
    # Keine Dopplungen: Eine Anwendung mit Kennzahl oben gibt ihre übrigen Zahlen dorthin ab und
    # entfällt unten. Was die große Zahl schon sagt, steht nicht noch einmal als Zeile da.
    top = {item.app: item for item in highlights}
    merged = [
        replace(
            item,
            figures=tuple(
                figure
                for figure in found.figures
                if not figure.label.startswith(SHOWN_BIG[item.app])
            ),
            more=found.more if found.more is not None and found.more[1] != item.href else None,
        )
        for item in highlights
        for found in sections
        if found.app == item.app
    ]
    notes = ()
    if held.missing and {SYSTEMS_APP, CERTIFICATES_APP, FIREWALL_APP, ADWATCH_APP} & set(allowed):
        notes = (stock.MISSING_NOTE,)
    return Overview(merged, [found for found in sections if found.app not in top], notes, team)
