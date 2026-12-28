"""Speicherplatz-Prognose: wann ein Laufwerk voll ist (seit 2.1.0).

Lineare Regression über die belegten Bytes der letzten Tage, wie ``predict_linear`` in
Prometheus. Die Zahl soll nicht mehr versprechen, als sie kann: ohne genug Messpunkte, ohne
Wachstum oder kurz nach einem Sprung gibt es keine Prognose, sondern den Grund dafür.
Seit 3.67.0 ein gemeinsames Modul: Es rechnet
auch für Data und Log der HANA (sap/disks.py).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

MIN_POINTS = 5
MIN_SPAN_DAYS = 7
MAX_DAYS = 3650
"""Weiter voraus rechnet die Prognose nicht: „mehr als zehn Jahre“ ist keine Aussage."""
UNCERTAIN_BELOW = 0.8
"""Bestimmtheitsmaß, unter dem die Prognose als unsicher gilt."""

REASON_FEW = "few"
REASON_FLAT = "flat"
REASON_FAR = "far"
REASON_TITLES = {
    REASON_FEW: "noch keine Prognose",
    REASON_FLAT: "wächst nicht",
    REASON_FAR: "wächst sehr langsam",
}


@dataclass(frozen=True)
class Sample:
    """Eine Messung eines Laufwerks."""

    at: datetime
    size_bytes: int
    free_bytes: int

    @property
    def used_bytes(self) -> int:
        return self.size_bytes - self.free_bytes


@dataclass(frozen=True)
class Forecast:
    """Ergebnis für ein Laufwerk: entweder ``days`` oder ein Grund, warum es keine Prognose gibt."""

    days: int | None = None
    """Tage, bis das Laufwerk bei gleichem Wachstum voll ist."""
    growth_per_day: float = 0.0
    """Wachstum der Belegung in Bytes je Tag."""
    uncertain: bool = False
    """Die Messpunkte streuen stark; die Zahl ist nur ein Anhalt."""
    reason: str = ""
    points: int = 0
    span_days: int = 0
    since: datetime | None = None
    """Gesetzt, wenn der Verlauf nach einem Sprung oder einer Größenänderung neu beginnt."""

    @property
    def reason_title(self) -> str:
        return REASON_TITLES.get(self.reason, "")


def _segment(samples: Sequence[Sample], jump_percent: int) -> tuple[list[Sample], bool]:
    """Die Messungen seit dem letzten Sprung oder der letzten Größenänderung."""
    start = 0
    for index in range(1, len(samples)):
        before, current = samples[index - 1], samples[index]
        jump = abs(current.used_bytes - before.used_bytes) * 100 > jump_percent * current.size_bytes
        if current.size_bytes != before.size_bytes or jump:
            start = index
    return list(samples[start:]), start > 0


def forecast(
    samples: Sequence[Sample], now: datetime, *, window_days: int = 30, jump_percent: int = 10
) -> Forecast:
    """Prognose aus den Messungen eines Laufwerks (beliebige Reihenfolge)."""
    cutoff = now - timedelta(days=window_days)
    ordered = sorted(
        (s for s in samples if s.at >= cutoff and s.size_bytes > 0), key=lambda s: s.at
    )
    segment, restarted = _segment(ordered, jump_percent)
    since = segment[0].at if restarted and segment else None
    span = (segment[-1].at - segment[0].at).total_seconds() / 86400 if segment else 0.0
    base = {"points": len(segment), "span_days": int(span), "since": since}
    if len(segment) < MIN_POINTS or span < MIN_SPAN_DAYS:
        return Forecast(reason=REASON_FEW, **base)

    xs = [(s.at - segment[0].at).total_seconds() / 86400 for s in segment]
    ys = [float(s.used_bytes) for s in segment]
    mean_x, mean_y = sum(xs) / len(xs), sum(ys) / len(ys)
    var_x = sum((x - mean_x) ** 2 for x in xs)
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True)) / var_x
    if slope <= 0:
        return Forecast(reason=REASON_FLAT, growth_per_day=slope, **base)
    intercept = mean_y - slope * mean_x
    total = sum((y - mean_y) ** 2 for y in ys)
    residual = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys, strict=True))
    fit = 1.0 if total == 0 else 1 - residual / total

    last = segment[-1]
    # Vom letzten Messwert aus gerechnet und um die Zeit seit der Messung gekürzt.
    remaining = last.free_bytes / slope - (now - last.at).total_seconds() / 86400
    if remaining > MAX_DAYS:
        return Forecast(reason=REASON_FAR, growth_per_day=slope, **base)
    return Forecast(
        days=max(0, math.ceil(remaining)),
        growth_per_day=slope,
        uncertain=fit < UNCERTAIN_BELOW,
        **base,
    )
