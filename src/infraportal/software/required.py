"""Soll/Ist der Software je Server (seit 3.69.0, docs/software.md).

Das Soll leitet sich aus Produkt und Sachgebiet des Servers ab,
ein eigenes Rollenfeld gibt es nicht. Nachinstalliert wird über die Installation dieser
Anwendung, nicht über SCCM.

- **Soll:** Ein Software-Produkt gehört auf einen Windows-Server, wenn es „auf allen
  Windows-Servern“ Pflicht ist, das Sachgebiet des Servers unter „Pflicht im Sachgebiet“ steht
  oder eines seiner Produkte unter „Pflicht bei Produkt“. Sachgebiet und Produkte kommen vom
  Server-Eintrag (Firewall-Management), der mit dem System verknüpft ist.
- **Ist:** dieselbe Zuordnung wie bei den Updates (UpgradeCode oder bestätigte Regel). Ohne
  Zuordnung lässt sich nicht prüfen; das Produkt steht dann unter „nicht prüfbar“.
- Server sind die Installationsziele: Windows mit einer Meldung im Inventar.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ..db import Database
from ..lists import split_list
from ..systems.models import SystemRecord
from ..team_term import TERM
from .repository import Installed, Product

REASON_ALL = "alle Windows-Server"


@dataclass(frozen=True)
class ServerFacts:
    team: str
    products: tuple[str, ...]


@dataclass(frozen=True)
class Gap:
    """Ein Produkt fehlt auf einem Server, auf den es gehört."""

    product_id: int
    product: str
    system_id: int
    system: str
    reason: str


@dataclass(frozen=True)
class ProductState:
    """Soll/Ist eines Produkts: wie viele Server es haben sollen, auf welchen es fehlt."""

    product: Product
    wanted: int
    missing: tuple[Gap, ...]

    @property
    def checkable(self) -> bool:
        return self.product.is_assigned


def server_facts(database: Database) -> dict[int, ServerFacts]:
    """Sachgebiet und Produkte je System, wie am verknüpften Server eingetragen."""
    with database.connect() as conn:
        rows = conn.execute(
            "SELECT system_id, team, products FROM servers WHERE system_id IS NOT NULL"
        ).fetchall()
    return {row["system_id"]: ServerFacts(row["team"], split_list(row["products"])) for row in rows}


def reason(product: Product, facts: ServerFacts | None) -> str | None:
    """Warum ``product`` auf den Server gehört, oder None."""
    if product.required_all:
        return REASON_ALL
    if facts is None:
        return None
    team = facts.team.casefold()
    if team and any(team == wanted.casefold() for wanted in product.required_teams):
        return f"{TERM.one} {facts.team}"
    wanted = {item.casefold() for item in product.required_products}
    found = next((item for item in facts.products if item.casefold() in wanted), None)
    return f"Produkt {found}" if found is not None else None


def states(
    products: Iterable[Product],
    targets: Sequence[SystemRecord],
    facts: dict[int, ServerFacts],
    installed: Sequence[Installed],
) -> list[ProductState]:
    """Soll/Ist aller Produkte mit Soll, nach Name."""
    by_system: dict[int, list[Installed]] = {}
    for entry in installed:
        by_system.setdefault(entry.system_id, []).append(entry)
    found: list[ProductState] = []
    for product in products:
        if not product.has_requirement:
            continue
        wanted = 0
        missing: list[Gap] = []
        for system in targets:
            why = reason(product, facts.get(system.id))
            if why is None:
                continue
            wanted += 1
            if not product.is_assigned:
                continue
            if not any(product.matches(entry) for entry in by_system.get(system.id, ())):
                missing.append(Gap(product.id, product.name, system.id, system.name, why))
        missing.sort(key=lambda gap: gap.system.casefold())
        found.append(ProductState(product, wanted, tuple(missing)))
    return sorted(found, key=lambda state: state.product.name.casefold())


def gaps(found: Iterable[ProductState]) -> list[Gap]:
    """Alle Lücken, nach Server und Produkt."""
    return sorted(
        (gap for state in found for gap in state.missing),
        key=lambda gap: (gap.system.casefold(), gap.product.casefold()),
    )
