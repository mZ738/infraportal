"""Software: von einer Umgebung in die nächste.

Produkt und Umgebung stehen am Server („Server / Systeme“); beide sind freier Text, hier ist kein
Name besonders. Vor dem Start sagt das Portal je Produkt, ob dieselbe Version in einer **anderen**
Umgebung desselben Produkts schon läuft, und nach einem gelungenen Auftrag schlägt es die Server
der übrigen Umgebungen vor. Beides ist ein Hinweis; es sperrt nichts und startet nichts.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from . import versions
from .deploy import STATE_OK, STATE_REBOOT, Job
from .installer import KIND_MSI
from .repository import Installation, InstallerFile

DONE_STATES = (STATE_OK, STATE_REBOOT)


@dataclass(frozen=True)
class Place:
    """Eine Umgebung, in der die Version schon läuft."""

    environment: str
    servers: tuple[str, ...]
    at: datetime | None
    """Jüngste Installation durch das Portal; None, wenn nur das Inventar sie kennt."""


@dataclass(frozen=True)
class Hint:
    """Für ein Produkt und die Umgebung gewählter Server."""

    product: str
    environment: str
    system_ids: tuple[int, ...]
    places: tuple[Place, ...]
    """Andere Umgebungen mit dieser Version; leer = noch in keiner."""


@dataclass(frozen=True)
class Landscape:
    """Sichtbare Server mit Produkten und Umgebung."""

    names: Mapping[int, str]
    products: Mapping[int, Sequence[str]]
    environments: Mapping[int, str]

    def environment(self, system_id: int) -> str:
        return self.environments.get(system_id, "").strip()


def same_version(installations: Iterable[Installation], file: InstallerFile) -> set[int]:
    """Server, auf denen laut Inventar genau die Version der Datei installiert ist."""
    wanted = versions.parse(file.version)
    if wanted is None:
        return set()
    msi = file.kind == KIND_MSI
    found = set()
    for item in installations:
        current = versions.parse(item.entry.version)
        if current is None or item.update:
            continue
        if not versions.is_newer(current, wanted, msi=msi):
            found.add(item.entry.system_id)
    return found


def hints(
    listed: Iterable[int], landscape: Landscape, placed: Mapping[int, datetime | None]
) -> list[Hint]:
    """Je Produkt und Umgebung der gezeigten Server ein Hinweis. Ein Produkt mit nur einer
    Umgebung bekommt keinen: Dort gibt es nichts zu vergleichen."""
    members: dict[str, dict[str, list[int]]] = {}
    for system_id in landscape.names:
        environment = landscape.environment(system_id)
        if environment:
            for product in landscape.products.get(system_id, ()):
                members.setdefault(product, {}).setdefault(environment, []).append(system_id)
    shown = set(listed)
    found = []
    for product in sorted(members, key=str.casefold):
        environments = members[product]
        if len({name.casefold() for name in environments}) < 2:
            continue
        for environment in sorted(environments, key=str.casefold):
            chosen = tuple(i for i in environments[environment] if i in shown)
            if not chosen:
                continue
            places = []
            for other in sorted(environments, key=str.casefold):
                if other.casefold() == environment.casefold():
                    continue
                done = [i for i in environments[other] if i in placed]
                if done:
                    moments = [at for i in done if (at := placed[i]) is not None]
                    names = sorted((landscape.names[i] for i in done), key=str.casefold)
                    places.append(Place(other, tuple(names), max(moments, default=None)))
            found.append(Hint(product, environment, chosen, tuple(places)))
    return found


@dataclass(frozen=True)
class NextStep:
    """Vorschlag nach einem gelungenen Auftrag."""

    system_ids: tuple[int, ...]
    environments: tuple[str, ...]


def next_step(
    jobs: Sequence[Job],
    candidates: Iterable[int],
    landscape: Landscape,
    placed: Iterable[int],
) -> NextStep | None:
    """Server derselben Produkte in den übrigen Umgebungen, auf denen die Version noch fehlt.
    None, solange nicht jeder Auftrag des Starts gelungen ist oder nichts übrig bleibt."""
    if not jobs or any(job.state not in DONE_STATES for job in jobs):
        return None
    done = {job.system_id for job in jobs if job.system_id is not None}
    seen = {landscape.environment(i).casefold() for i in done} - {""}
    products = {name for i in done for name in landscape.products.get(i, ())}
    if not seen or not products:
        return None
    skip = done | set(placed)
    rest = [
        system_id
        for system_id in candidates
        if system_id not in skip
        and (environment := landscape.environment(system_id))
        and environment.casefold() not in seen
        and products.intersection(landscape.products.get(system_id, ()))
    ]
    if not rest:
        return None
    return NextStep(
        tuple(rest),
        tuple(sorted({landscape.environment(i) for i in rest}, key=str.casefold)),
    )
