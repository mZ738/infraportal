"""Automic: Laufzeiten als Linie, Inline-SVG ohne JavaScript.

Wie der Verlauf einer Lizenz (``licenses/history.py``): Die Content-Security-Policy erlaubt keine
Inline-Styles, die Beschriftung steht deshalb in der SVG. Damit sie bei jeder Breite lesbar bleibt,
gibt es eine breite und eine schmale Fassung, das CSS zeigt eine davon. Die Werte stehen zusätzlich
in einer Tabelle.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo

HEIGHT = 240
LEFT, RIGHT, TOP, BOTTOM = 70, 18, 14, 30
WIDE, NARROW = 1100, 400
_STEPS = (
    *(1, 2, 5, 10, 15, 30),
    *(60, 120, 300, 600, 900, 1800),
    *(3600, 7200, 10800, 21600, 43200),
)
SHORT_SPAN = timedelta(days=3)
"""Bis zu dieser Spanne tragen die Marken auch die Uhrzeit."""


@dataclass(frozen=True)
class Tick:
    label: str
    at: float
    anchor: str = "middle"


@dataclass(frozen=True)
class Chart:
    width: int
    line: str
    """Punkte für ``<polyline points>``."""
    dots: tuple[tuple[float, float, str], ...]
    """x, y und Hinweis je Punkt."""
    y_ticks: tuple[Tick, ...]
    x_ticks: tuple[Tick, ...]
    usual: float | None
    """y der Linie „üblich“ (Median)."""
    HEIGHT: int = HEIGHT
    LEFT: int = LEFT

    @property
    def right(self) -> int:
        return self.width - RIGHT

    @property
    def bottom(self) -> int:
        return HEIGHT - BOTTOM


def step_for(highest: float) -> int:
    """Abstand runder Teilstriche (Sekunden, Minuten, Stunden, Tage), höchstens vier Abschnitte."""
    for step in _STEPS:
        if highest <= step * 4:
            return step
    return 86400 * math.ceil(highest / (4 * 86400))


def axis_label(seconds: int) -> str:
    """„30 s“, „1:30 min“, „5 min“, „1:30 h“, „3 h“, „2 Tage“."""
    for size, unit, lower in ((86400, "Tage", 3600), (3600, "h", 60), (60, "min", 1)):
        if seconds < size:
            continue
        whole, rest = divmod(seconds, size)
        if unit == "Tage":
            if rest:
                continue  # 36 Stunden bleiben Stunden
            return "1 Tag" if whole == 1 else f"{whole} Tage"
        return f"{whole}:{rest // lower:02d} {unit}" if rest else f"{whole} {unit}"
    return f"{seconds} s"


def duration_chart(
    points: Sequence[tuple[datetime, float, str]],
    zone: tzinfo,
    *,
    usual: float | None = None,
    width: int = WIDE,
    marks: int = 5,
    clock: bool = True,
) -> Chart | None:
    """Linie aus (Zeitpunkt, Sekunden, Hinweis), älteste zuerst; ``None`` unter zwei Punkten."""
    if len(points) < 2:
        return None
    first, last = points[0][0], points[-1][0]
    span = max((last - first).total_seconds(), 1.0)
    highest = max([seconds for _, seconds, _ in points] + [usual or 0.0, 1.0])
    step = step_for(highest)
    top = math.ceil(highest / step) * step
    inner_w, inner_h = width - LEFT - RIGHT, HEIGHT - TOP - BOTTOM

    def x_of(moment: datetime) -> float:
        return round(LEFT + (moment - first).total_seconds() / span * inner_w, 1)

    def y_of(seconds: float) -> float:
        return round(TOP + inner_h - seconds / top * inner_h, 1)

    pattern = "%d.%m. %H:%M" if clock and last - first <= SHORT_SPAN else "%d.%m.%Y"
    x_ticks: list[Tick] = []
    for index in range(marks):
        moment = first + (last - first) * index / (marks - 1)
        text = moment.astimezone(zone).strftime(pattern)
        if any(tick.label == text for tick in x_ticks):
            continue
        anchor = "start" if index == 0 else "end" if index == marks - 1 else "middle"
        x_ticks.append(Tick(text, x_of(moment), anchor))
    dots = tuple((x_of(moment), y_of(seconds), hint) for moment, seconds, hint in points)
    return Chart(
        width=width,
        line=" ".join(f"{x},{y}" for x, y, _ in dots),
        dots=dots,
        y_ticks=tuple(
            Tick(axis_label(value), y_of(value)) for value in range(0, int(top) + 1, step)
        ),
        x_ticks=tuple(x_ticks),
        usual=y_of(usual) if usual is not None else None,
    )


def both_widths(
    points: Sequence[tuple[datetime, float, str]],
    zone: tzinfo,
    *,
    usual: float | None = None,
    clock: bool = True,
) -> list[Chart]:
    """Breite und schmale Fassung; leer, wenn es für eine Linie nicht reicht. ``clock=False``:
    Die Punkte sind Tage, keine Zeitpunkte."""
    found = [
        duration_chart(points, zone, usual=usual, width=width, marks=marks, clock=clock)
        for width, marks in ((WIDE, 5), (NARROW, 3))
    ]
    return [chart for chart in found if chart is not None]
