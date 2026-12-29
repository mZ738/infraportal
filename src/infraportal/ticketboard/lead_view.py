"""Durchlaufzeit und Alter der offenen Tickets: was Seite und Export daraus zeigen."""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from .leadtime import LeadRepository, first_month, month_of, next_month
from .view import History, line

FEW = 5
"""Unter so vielen Tickets sagt der Wert eines Monats wenig aus; er steht mit Hinweis da."""
SHARE = 0.85


@dataclass(frozen=True)
class Lead:
    """Durchlaufzeit einer Gruppe abgeschlossener Tickets, in Tagen."""

    count: int
    median: float = 0.0
    most: float = 0.0
    """So lange dauerten 85 % der Tickets höchstens."""

    @property
    def few(self) -> bool:
        return 0 < self.count < FEW


def summarize(days: Sequence[float]) -> Lead:
    if not days:
        return Lead(0)
    ordered = sorted(days)
    return Lead(len(days), statistics.median(ordered), ordered[math.ceil(SHARE * len(days)) - 1])


def days_text(value: float) -> str:
    return f"{value:.1f}".replace(".", ",")


@dataclass(frozen=True)
class MonthRow:
    project: str
    """Leer: alle Projekte zusammen."""
    month: date
    lead: Lead
    running: bool
    partial: bool
    """Der Monat ist noch nicht ganz nachgeladen."""

    @property
    def notes(self) -> list[str]:
        found = [
            ("läuft noch", self.running),
            ("noch nicht vollständig geladen", self.partial),
            ("wenig aussagekräftig", self.lead.few),
        ]
        return [text for text, applies in found if applies]


def month_rows(
    project: str,
    values: Mapping[date, Sequence[float]],
    covered: date,
    today: date,
) -> list[MonthRow]:
    """Der laufende Monat zuerst, zurück bis zum ältesten gelesenen Tag ``covered``."""
    rows: list[MonthRow] = []
    month = max(first_month(today), month_of(covered))
    while month <= today:
        rows.append(
            MonthRow(
                project,
                month,
                summarize(values.get(month, ())),
                running=month == month_of(today),
                partial=covered > month,
            )
        )
        month = next_month(month)
    return rows[::-1]


@dataclass(frozen=True)
class LeadView:
    months: list[MonthRow]
    projects: list[tuple[str, Lead]]
    """Je Projekt über die ganze Zeit; leer mit gewähltem Projekt."""
    ages: dict[str, list[str]]
    chart: History
    """Median je Monat, ohne Monate mit zu wenigen Tickets."""
    names: list[str]
    covered: date | None
    """Ältester Tag, ab dem alle gezeigten Projekte vollständig sind; None ohne Stand."""
    loading: bool
    exact: bool


def lead_view(repository: LeadRepository, project: str, today: date) -> LeadView:
    spans = repository.spans()
    shown = {name: span for name, span in spans.items() if not project or name == project}
    names = sorted(spans, key=str.casefold)
    ages = repository.ages(project)
    if not shown:
        return LeadView([], [], ages, History(), names, None, False, True)
    covered = max(span.oldest for span in shown.values())
    per_month: dict[date, list[float]] = {}
    per_project: dict[str, list[float]] = {name: [] for name in shown}
    for name, month, days in repository.closed(project):
        per_month.setdefault(month, []).append(days)
        per_project.setdefault(name, []).append(days)
    months = month_rows(project, per_month, covered, today)
    return LeadView(
        months=months,
        projects=[]
        if project
        else [
            (name, summarize(days))
            for name, days in sorted(per_project.items(), key=lambda item: item[0].casefold())
        ],
        ages=ages,
        chart=line({r.month: r.lead.median for r in months if r.lead.count >= FEW}),
        names=names,
        covered=covered,
        loading=covered > first_month(today),
        exact=all(span.exact for span in shown.values()),
    )


def export_rows(repository: LeadRepository, project: str, today: date) -> list[MonthRow]:
    """Je Projekt und Monat eine Zeile, für den Export."""
    values: dict[str, dict[date, list[float]]] = {}
    for name, month, days in repository.closed(project):
        values.setdefault(name, {}).setdefault(month, []).append(days)
    rows: list[MonthRow] = []
    for name, span in sorted(repository.spans().items(), key=lambda item: item[0].casefold()):
        if not project or name == project:
            rows += month_rows(name, values.get(name, {}), span.oldest, today)
    return rows
