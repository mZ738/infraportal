"""Seiten für lange Listen.

Die Benutzerliste hat seit 1.22.0 Seiten, Zertifikate und Server seit 1.24.0 (vorher "Weitere
anzeigen"). Die Vorlage dazu: templates/_pager.html.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlencode

_WINDOW = 2
"""So viele Seiten links und rechts der aktuellen werden als Zahl angezeigt."""


@dataclass(frozen=True)
class Page:
    number: int
    pages: int
    size: int
    total: int

    @property
    def start(self) -> int:
        """Index des ersten Eintrags der Seite (für eine Python-Liste)."""
        return (self.number - 1) * self.size

    @property
    def end(self) -> int:
        return min(self.start + self.size, self.total)

    @property
    def first(self) -> int:
        """Nummer des ersten Eintrags für die Anzeige ("21 bis 40 von 57"); 0 bei leerer Liste."""
        return self.start + 1 if self.total else 0

    @property
    def number_text(self) -> str:
        """Für die Adresse einer anderen Liste auf derselben Seite; Seite 1 = leer."""
        return str(self.number) if self.number > 1 else ""

    @property
    def window(self) -> list[int | None]:
        """Anzuzeigende Seitenzahlen; None steht für eine Lücke (…)."""
        shown = {1, self.pages}
        shown.update(range(self.number - _WINDOW, self.number + _WINDOW + 1))
        numbers = sorted(n for n in shown if 1 <= n <= self.pages)
        result: list[int | None] = []
        for n in numbers:
            if result and n - (result[-1] or 0) > 1:
                result.append(None)
            result.append(n)
        return result


def paginate(total: int, raw: str | int | None, size: int) -> Page:
    """Seite ``raw`` (aus der Adresse, beliebiger Text) auf den gültigen Bereich begrenzt."""
    pages = max(1, -(-total // size))
    text = str(raw or "").strip()
    number = int(text) if text.isascii() and text.isdigit() and len(text) < 10 else 1
    return Page(number=min(max(number, 1), pages), pages=pages, size=size, total=total)


def sort_url(
    query: Mapping[str, str], column: str, *, current: str, descending: bool, default: str
) -> str:
    """Query-String für einen Spaltenkopf: erneuter Klick auf die aktive Spalte kehrt um."""
    direction = "asc" if column != current or descending else "desc"
    full = {k: v for k, v in query.items() if v}
    if column != default or direction != "asc":
        full["sort"] = column
        full["dir"] = direction
    return "?" + urlencode(full) if full else ""


def page_url(query: Mapping[str, str], number: int, key: str = "page") -> str:
    """Query-String für eine Seite; Seite 1 ohne Parameter."""
    full = {k: v for k, v in query.items() if v and k != key}
    if number > 1:
        full[key] = str(number)
    return "?" + urlencode(full) if full else ""
