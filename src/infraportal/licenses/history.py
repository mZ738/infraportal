"""Verlauf der Nutzung einer Lizenz als Linie (seit 3.42.0).

Die Zahlen ändern sich nur, wenn jemand sie einträgt; dazwischen gilt der letzte Stand. Deshalb
eine Stufenlinie: waagerecht bis zur nächsten Änderung, dann senkrecht. Inline-SVG ohne
JavaScript; die Werte stehen zusätzlich in der Tabelle darunter.

Die Content-Security-Policy erlaubt keine Inline-Styles, die Beschriftung steht deshalb in der
SVG und wächst mit ihr. Damit sie bei jeder Breite lesbar bleibt, gibt es zwei Fassungen mit
eigenem Seitenverhältnis: breit (fünf Datumsmarken) und schmal (drei); das CSS zeigt eine davon.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from .models import UsagePoint

HEIGHT = 240
LEFT, RIGHT, TOP, BOTTOM = 48, 18, 14, 30
WIDE, NARROW = 1100, 400
"""Breite der viewBox; die Höhe ist gleich, das Seitenverhältnis unterscheidet sich."""


@dataclass(frozen=True)
class Tick:
    label: str
    at: float
    """y (Teilstrich der Werte) bzw. x (Datumsmarke) in Koordinaten der viewBox."""
    anchor: str = "middle"


@dataclass(frozen=True)
class UsageChart:
    width: int
    used: str
    """Punkte der Linie „genutzt“ für ``<polyline points>``; leer, wenn es keine gibt."""
    purchased: str
    top: int
    first: datetime
    last: datetime
    y_ticks: tuple[Tick, ...]
    x_ticks: tuple[Tick, ...]
    HEIGHT: int = HEIGHT
    LEFT: int = LEFT
    RIGHT: int = RIGHT
    TOP: int = TOP
    BOTTOM: int = BOTTOM

    @property
    def right(self) -> int:
        return self.width - self.RIGHT

    @property
    def bottom(self) -> int:
        return self.HEIGHT - self.BOTTOM


def nice_top(highest: int) -> tuple[int, int]:
    """Obergrenze und Abstand runder Teilstriche (1, 2, 5 mal 10^n), höchstens vier Abschnitte."""
    highest = max(highest, 1)
    magnitude = 10 ** max(math.floor(math.log10(highest)) - 1, 0)
    for step in (magnitude * factor for factor in (1, 2, 5, 10, 20, 50, 100)):
        top = math.ceil(highest / step) * step
        if top // step <= 4:
            return top, step
    return highest, highest


def _steps(
    points: Sequence[UsagePoint],
    value: Callable[[UsagePoint], int | None],
    x_of: Callable[[datetime], float],
    y_of: Callable[[int], float],
    end: datetime,
) -> str:
    coords: list[str] = []
    previous: float | None = None
    for point in points:
        number = value(point)
        if number is None:
            previous = None
            continue
        x, y = x_of(point.at), y_of(number)
        if previous is not None and abs(y - previous) < 0.05:
            continue  # gleicher Wert (z. B. nur die andere Zahl geändert): keine Stufe
        if previous is not None:
            coords.append(f"{x:.1f},{previous:.1f}")
        coords.append(f"{x:.1f},{y:.1f}")
        previous = y
    if previous is not None and coords:
        coords.append(f"{x_of(end):.1f},{previous:.1f}")
    return " ".join(coords) if len(coords) >= 2 else ""


def usage_chart(
    history: Sequence[UsagePoint],
    now: datetime,
    width: int = WIDE,
    marks: int = 5,
    day: Callable[[datetime], str] | None = None,
) -> UsageChart | None:
    """Linie aus dem Verlauf (neueste zuerst, wie ``usage_history``); None ohne Zahlen.

    ``day`` formatiert die Datumsmarken (Vorgabe TT.MM.JJJJ in UTC; die Seite reicht die
    Zeitzone der Anzeige herein)."""
    points = sorted(history, key=lambda point: point.at)
    numbers = [
        number for point in points for number in (point.used, point.purchased) if number is not None
    ]
    if not points or not numbers:
        return None
    label = day or (lambda moment: moment.strftime("%d.%m.%Y"))
    first, last = points[0].at, max(now, points[-1].at)
    span = max((last - first).total_seconds(), 1.0)
    top, step = nice_top(max(numbers))
    inner_w, inner_h = width - LEFT - RIGHT, HEIGHT - TOP - BOTTOM

    def x_of(moment: datetime) -> float:
        return LEFT + (moment - first).total_seconds() / span * inner_w

    def y_of(number: int) -> float:
        return TOP + inner_h - number / top * inner_h

    y_ticks = tuple(Tick(str(value), y_of(value)) for value in range(0, top + 1, step))
    x_ticks: list[Tick] = []
    seen: set[str] = set()
    count = max(marks, 2)
    for index in range(count):
        moment = first + (last - first) * index / (count - 1)
        text = label(moment)
        if text in seen:
            continue  # kurzer Verlauf: dasselbe Datum nur einmal
        seen.add(text)
        anchor = "start" if index == 0 else "end" if index == count - 1 else "middle"
        x_ticks.append(Tick(text, x_of(moment), anchor))
    return UsageChart(
        width=width,
        used=_steps(points, lambda point: point.used, x_of, y_of, last),
        purchased=_steps(points, lambda point: point.purchased, x_of, y_of, last),
        top=top,
        first=first,
        last=last,
        y_ticks=y_ticks,
        x_ticks=tuple(x_ticks),
    )
