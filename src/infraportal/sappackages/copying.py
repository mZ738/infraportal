"""Punkte eines Systems auf andere Systeme derselben Checkliste kopieren.

Kopiert wird die Aufgabe, nicht der Stand der Runde: Name, Beschreibung, verantwortliche Person und
Reihenfolge, wie „Alle auf Offen setzen“ sie auch stehen lässt. Status, Datum, Ticket und Aufgabe
beginnen neu. Mandanten gehören zum System der Quelle und kommen nur auf Wunsch mit.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass

from .models import Item, ItemData


@dataclass(frozen=True)
class Plan:
    """Was ein Zielsystem bekommt."""

    system: str
    new: tuple[ItemData, ...]
    skipped: tuple[str, ...]
    """Punkte, deren Namen das Ziel schon hat."""


def title_key(title: str) -> str:
    return " ".join(title.split()).casefold()


def plan(
    items: Sequence[Item],
    system: str,
    existing: Iterable[str],
    people: Collection[int],
    *,
    tenants: bool = False,
) -> Plan:
    """``existing``: Namen der Punkte am Ziel. Verglichen wird nur mit ihnen, nicht untereinander:
    Je Mandant ein Punkt gleichen Namens ist an der Quelle erlaubt und kommt vollständig mit.

    ``people``: wählbare Personen; wer es nicht mehr ist, wird nicht neu eingetragen."""
    taken = {title_key(title) for title in existing}
    new = [
        ItemData(
            checklist=item.checklist,
            title=item.title,
            description=item.description,
            tenants=item.tenants if tenants else "",
            assignee_id=item.assignee_id if item.assignee_id in people else None,
            system=system,
        )
        for item in items
        if title_key(item.title) not in taken
    ]
    skipped = [item.title for item in items if title_key(item.title) in taken]
    return Plan(system, tuple(new), tuple(skipped))
