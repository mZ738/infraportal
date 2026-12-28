"""Übersicht der Laufzeiten über alle Server (seit 3.72.0): Zeilen, Filter, Sortierung."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from .runtime_support import SUPPORT_ENDED, SUPPORT_ENDING, SUPPORT_OK, SUPPORT_UNKNOWN, Support
from .runtimes import PRODUCT_TITLES, Runtime, numbers

SUPPORT_FILTERS = {
    SUPPORT_ENDED: "ohne Support",
    SUPPORT_ENDING: "Support endet in … Tagen",
    SUPPORT_OK: "im Support",
    SUPPORT_UNKNOWN: "Support-Ende unbekannt",
}
DEFAULT_DAYS = 90
MAX_DAYS = 3650


@dataclass(frozen=True)
class Row:
    system_id: int
    system: str
    runtime: Runtime
    support: Support


@dataclass(frozen=True)
class Selection:
    """Die Filter der Übersicht, bereinigt: Ungültiges fällt auf die Vorgabe zurück."""

    product: str = ""
    below: str = ""
    support: str = ""
    days: int = DEFAULT_DAYS
    used: bool = False

    @property
    def active(self) -> bool:
        return bool(self.product or self.below or self.support or self.used)

    @property
    def params(self) -> dict[str, str]:
        """Dieselbe Auswahl als Parameter der Adresse, für die Seiten und den Export."""
        parts = {
            "product": self.product,
            "below": self.below,
            "support": self.support,
            "days": str(self.days) if self.support == SUPPORT_ENDING else "",
            "used": "1" if self.used else "",
        }
        return {key: value for key, value in parts.items() if value}


def selection(
    product: str = "", below: str = "", support: str = "", days: str = "", used: str = ""
) -> Selection:
    limit = below.strip()
    text = days.strip()
    count = int(text) if text.isascii() and text.isdigit() else DEFAULT_DAYS
    return Selection(
        product=product if product in PRODUCT_TITLES else "",
        below=".".join(str(part) for part in numbers(limit)),
        support=support if support in SUPPORT_FILTERS else "",
        days=min(max(count, 1), MAX_DAYS),
        used=used.strip() not in ("", "0"),
    )


def select(
    rows: Iterable[Row],
    *,
    today: date,
    product: str = "",
    below: str = "",
    support: str = "",
    days: int = DEFAULT_DAYS,
    used: bool = False,
) -> list[Row]:
    """Die passenden Zeilen, sortiert nach Produkt, Version (als Zahlen) und Server.

    ``below`` vergleicht Zahlen („8.10“ ist größer als „8.3“); ein Text ohne Zahl filtert nicht.
    ``support=ending`` meint: endet in höchstens ``days`` Tagen und ist noch nicht vorbei.
    """
    limit = numbers(below)
    found: list[Row] = []
    for row in rows:
        runtime = row.runtime
        if product and runtime.product != product:
            continue
        if limit and not (runtime.numbers and runtime.numbers < limit):
            continue
        if used and not runtime.in_use:
            continue
        ends = row.support.ends
        if support == SUPPORT_ENDING:
            if ends is None or not 0 <= (ends - today).days <= days:
                continue
        elif support == SUPPORT_ENDED:
            if ends is None or ends >= today:
                continue
        elif support == SUPPORT_OK:
            if ends is None or ends < today:
                continue
        elif support == SUPPORT_UNKNOWN and ends is not None:
            continue
        found.append(row)
    found.sort(
        key=lambda row: (
            row.runtime.product,
            row.runtime.numbers,
            row.system.casefold(),
            row.runtime.version,
            row.runtime.path.casefold(),
        )
    )
    return found


__all__ = ["DEFAULT_DAYS", "SUPPORT_FILTERS", "Row", "Selection", "select", "selection"]
