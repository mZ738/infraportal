"""Doku-Lücken: Server und Produkte, zu denen es kein Dokument gibt (docs/dokumentation.md).

Ein Server ist beschrieben, wenn ein Dokument mit ``#systems/…`` oder ``#firewall/servers/…`` auf
ihn verweist. Ein Produkt ist beschrieben, wenn es seine Seite unter „Produkte“ gibt, ein Dokument
auf das gleichnamige Software-Produkt verweist oder auf einen der Server mit dem Produkt. Es zählen
die Dokumente aller Teams, archivierte und fehlende nicht. Die Pflegeliste zeigt die Lücken, der
Reifegrad fragt nach dem Gegenteil (:func:`documented_systems`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

from ..lists import split_list

SYSTEM_REF, SERVER_REF, SOFTWARE_REF = "systems", "firewall/servers", "software/products"
REF_KINDS = (SYSTEM_REF, SERVER_REF, SOFTWARE_REF)

Ref = tuple[str, int]


@dataclass(frozen=True)
class ServerFact:
    """Ein Server mit seinen Angaben; er steht im Inventar, im Firewall-Management oder beidem."""

    name: str
    system_id: int | None = None
    server_id: int | None = None
    environment: str = ""
    team: str = ""
    products: str = ""

    @property
    def refs(self) -> tuple[Ref, ...]:
        found = ((SYSTEM_REF, self.system_id), (SERVER_REF, self.server_id))
        return tuple((kind, number) for kind, number in found if number is not None)


@dataclass(frozen=True)
class Inventory:
    servers: tuple[ServerFact, ...] = ()
    software: Mapping[int, str] = field(default_factory=dict)
    """Software-Produkte nach Nummer, für Verweise ``#software/products/…``."""


InventorySource = Callable[[], Inventory]


@dataclass(frozen=True)
class ProductGap:
    name: str
    teams: tuple[str, ...]
    servers: int


@dataclass(frozen=True)
class Gaps:
    servers: tuple[ServerFact, ...] = ()
    products: tuple[ProductGap, ...] = ()
    environments: tuple[str, ...] = ()
    """Zur Auswahl des Filters: was an den Servern vorkommt."""
    product_names: tuple[str, ...] = ()

    @property
    def count(self) -> int:
        return len(self.servers) + len(self.products)


def documented_systems(
    inventory: Inventory, referenced: frozenset[Ref], pages: frozenset[str]
) -> frozenset[int]:
    """Systeme, die selbst oder über eines ihrer Produkte beschrieben sind, nach denselben Regeln
    wie :func:`find_gaps`. Nur Nummern: Welches Dokument es ist, erfährt der Aufrufer nicht."""
    gaps = find_gaps(inventory, referenced, pages)
    bare = {server.system_id for server in gaps.servers}
    missing = {product.name.casefold() for product in gaps.products}
    return frozenset(
        server.system_id
        for server in inventory.servers
        if server.system_id is not None
        and (
            server.system_id not in bare
            or any(name.casefold() not in missing for name in split_list(server.products))
        )
    )


def _spelled(values: Iterable[str]) -> dict[str, str]:
    """Klein → wie zuerst geschrieben, sortiert."""
    found: dict[str, str] = {}
    for value in values:
        if value:
            found.setdefault(value.casefold(), value)
    return dict(sorted(found.items()))


def find_gaps(
    inventory: Inventory,
    referenced: frozenset[Ref],
    pages: frozenset[str],
    *,
    team: str = "",
    environment: str = "",
    product: str = "",
) -> Gaps:
    """``pages``: Namen der vorhandenen Produktseiten, klein. Die Filter vergleichen ohne Groß-
    und Kleinschreibung; ein leerer filtert nicht."""
    in_team = [
        server
        for server in inventory.servers
        if not team or server.team.casefold() == team.casefold()
    ]
    chosen = [
        server
        for server in in_team
        if (not environment or server.environment.casefold() == environment.casefold())
        and (
            not product
            or product.casefold() in {name.casefold() for name in split_list(server.products)}
        )
    ]
    documented = {
        name.casefold()
        for number, name in inventory.software.items()
        if (SOFTWARE_REF, number) in referenced
    }
    users: dict[str, list[ServerFact]] = {}
    spelled = _spelled(name for server in chosen for name in split_list(server.products))
    for server in chosen:
        for key in {name.casefold() for name in split_list(server.products)}:
            users.setdefault(key, []).append(server)
    products = [
        ProductGap(
            name,
            tuple(_spelled(server.team for server in users[key]).values()),
            len(users[key]),
        )
        for key, name in spelled.items()
        if key not in pages
        and key not in documented
        and (not product or key == product.casefold())
        and not any(referenced.intersection(server.refs) for server in users[key])
    ]
    return Gaps(
        servers=tuple(
            sorted(
                (server for server in chosen if not referenced.intersection(server.refs)),
                key=lambda server: server.name.casefold(),
            )
        ),
        products=tuple(products),
        environments=tuple(_spelled(server.environment for server in in_team).values()),
        product_names=tuple(
            _spelled(name for server in in_team for name in split_list(server.products)).values()
        ),
    )
