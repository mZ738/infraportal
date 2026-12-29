"""Software: Server für einen Auftrag nach Produkt und Umgebung eingrenzen, der Hinweis auf andere
Umgebungen und der Vorschlag für den nächsten Auftrag (gemeinsam für Produkte und Updates)."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlencode

from fastapi import Request

from ...lists import split_list
from ...systems.models import SystemRecord
from ..deploy import Job
from ..patchdeploy import KIND_UPDATE
from ..repository import Product
from ..rollout import Hint, Landscape, hints, next_step, same_version
from .common import PREFIX
from .context import SoftwareContext


@dataclass(frozen=True)
class Selection:
    systems: list[SystemRecord]
    """Gezeigte Server: passend zum Filter oder schon gewählt."""
    total: int
    product: str
    environment: str
    product_choices: list[str]
    environment_choices: list[str]
    server_products: dict[int, str]
    server_environments: dict[int, str]
    hints: list[Hint]

    @property
    def narrowed(self) -> bool:
        return bool(self.product or self.environment)


@dataclass(frozen=True)
class NextOrder:
    """Knopf „Weiter mit den übrigen Umgebungen“."""

    url: str
    count: int
    environments: tuple[str, ...]


def asked_filter(request: Request) -> tuple[str, str]:
    """Produkt und Umgebung aus der Adresse; sie bleiben dort auch beim Absenden."""
    params = request.query_params
    return params.get("product", "").strip()[:200], params.get("environment", "").strip()[:200]


def landscape(ctx: SoftwareContext, systems: Sequence[SystemRecord]) -> Landscape:
    return Landscape(
        names={system.id: system.name for system in systems},
        products={key: split_list(text) for key, text in ctx.systems.products().items()},
        environments=ctx.environments(),
    )


def select(
    ctx: SoftwareContext,
    every: Sequence[SystemRecord],
    kept: Collection[str],
    product: str,
    environment: str,
    placed: Mapping[int, datetime | None],
) -> Selection:
    """Die Liste ``every`` eingrenzen. Zur Wahl steht nur, was unter diesen Servern vorkommt; ein
    unbekannter Wert filtert nicht. Schon gewählte Server (``kept``) bleiben immer sichtbar.
    Verglichen wird mit allen Servern, auf denen installiert werden kann, nicht nur mit
    ``every``: Ein Update ist auf dem Testserver längst nicht mehr offen."""
    everyone = ctx.install_targets()
    land = landscape(ctx, everyone)
    product_choices = sorted(
        {name for system in every for name in land.products.get(system.id, ())}, key=str.casefold
    )
    environment_choices = sorted(
        {name for system in every if (name := land.environment(system.id))}, key=str.casefold
    )
    product = product if product in product_choices else ""
    environment = environment if environment in environment_choices else ""
    systems = [
        system
        for system in every
        if str(system.id) in kept
        or (
            (not product or product in land.products.get(system.id, ()))
            and (not environment or land.environment(system.id) == environment)
        )
    ]
    return Selection(
        systems=systems,
        total=len(every),
        product=product,
        environment=environment,
        product_choices=product_choices,
        environment_choices=environment_choices,
        server_products={s.id: ", ".join(land.products.get(s.id, ())) for s in systems},
        server_environments={s.id: land.environment(s.id) for s in systems},
        hints=hints([system.id for system in systems], land, placed),
    )


def product_places(ctx: SoftwareContext, product: Product) -> dict[int, datetime | None]:
    """Server mit der neuesten Version des Produkts: aus den Aufträgen (mit Zeitpunkt) und aus dem
    Inventar (ohne)."""
    file = product.latest
    if file is None:
        return {}
    found: dict[int, datetime | None] = dict.fromkeys(
        same_version(ctx.repository.installations(product), file)
    )
    found.update(ctx.installer.jobs.succeeded(product_id=product.id, version=file.version))
    return found


def update_places(ctx: SoftwareContext, name: str) -> dict[int, datetime | None]:
    """Server, auf denen ein Auftrag das Update (``KB…``) installiert hat."""
    return dict(ctx.installer.jobs.succeeded(update=name))


def next_order(ctx: SoftwareContext, jobs: Sequence[Job], limit: int) -> NextOrder | None:
    """Der nächste Auftrag nach einem gelungenen Start, vorbelegt mit den Servern der übrigen
    Umgebungen; None, wenn es keinen gibt oder inzwischen eine andere Version im Ordner liegt."""
    if not jobs:
        return None
    first = jobs[0]
    targets = ctx.install_targets()
    if first.kind == KIND_UPDATE:
        article = first.product.removeprefix("KB")
        offered = ctx.systems.deployed_states(article)
        candidates = [system.id for system in targets if system.id in offered]
        placed = update_places(ctx, first.product)
        path = f"{PREFIX}/patches/{article}/install"
    elif first.product_id is not None:
        product = ctx.repository.get_product(first.product_id)
        if product is None or product.latest is None or product.latest.version != first.version:
            return None
        candidates = [system.id for system in targets]
        placed = product_places(ctx, product)
        path = f"{PREFIX}/products/{product.id}/install"
    else:
        return None
    step = next_step(jobs, candidates, landscape(ctx, targets), placed)
    if step is None:
        return None
    query = urlencode([("system", str(i)) for i in step.system_ids[:limit]])
    return NextOrder(f"{path}?{query}", len(step.system_ids[:limit]), step.environments)
