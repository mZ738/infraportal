"""Server / Systeme: Reifegrad für die Liste und für die Seite eines Servers.

Gerechnet wird in ``maturity.py``; hier kommen die Eingaben zusammen, für alle Server der Liste
aus derselben Auswertung (``ListView``) und für einen aus dem, was seine Seite ohnehin liest.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlencode

from fastapi import Request

from ...config import DOCS_APP, VULNERABILITIES_APP
from ...ui.kit import can_write, may_write_in, sees
from ..checks import Findings
from ..health import Health
from ..maturity import (
    BAND_FAIR,
    BAND_GOOD,
    BAND_NONE,
    BAND_TITLES,
    BAND_WEAK,
    CERTIFICATES,
    DEFENDER,
    DISK,
    DOCUMENTATION,
    INVENTORY,
    OWNER,
    PATCH,
    RUNTIMES,
    SERVICES,
    SUPPORT,
    VULNERABILITIES,
    Inputs,
    Rating,
    by_score,
    rate,
)
from ..maturity_reasons import Facts, Reason, failed_reasons, skipped_reasons
from ..maturity_store import MaturityStore
from ..models import INVENTORY_AUTO, SystemRecord
from .common import DISK_FULL_PERCENT, PREFIX, ListView
from .context import SystemsContext

SORT_NAME = "name"
SORT_MATURITY = "reifegrad"
SORTS = (SORT_NAME, SORT_MATURITY)
BAND_OPTIONS = {
    BAND_GOOD: "gut",
    BAND_FAIR: "mittel",
    BAND_WEAK: "schwach",
    BAND_NONE: "ohne Bewertung",
}


def valid_band(band: str) -> str:
    return band if band in BAND_TITLES else ""


def ratings_of(ctx: SystemsContext, view: ListView) -> dict[int, Rating]:
    """Bewertung der Server einer Liste, nach Nummer."""
    sources = ctx.akte.maturity
    inputs = Inputs(
        health=view.health,
        findings=view.findings,
        failed_ids=view.failed_ids,
        full_ids=view.full_ids,
        filling_ids=view.filling_ids,
        vulnerabilities=ctx.vulnerability_counts() if ctx.vulnerability_counts else None,
        details=MaturityStore(ctx.repository.database).details(),
        documented=sources.documented() if sources.documented is not None else None,
    )
    return {system.id: rate(system, inputs) for system in view.systems}


def in_band(
    systems: Iterable[SystemRecord], ratings: dict[int, Rating], band: str
) -> list[SystemRecord]:
    """Nur Server dieser Stufe; leer = alle."""
    return [system for system in systems if not band or ratings[system.id].band == band]


def sorted_systems(
    systems: list[SystemRecord], ratings: dict[int, Rating], sort: str, descending: bool
) -> list[SystemRecord]:
    """Die Liste kommt nach Name sortiert; bei gleichem Reifegrad bleibt sie es."""
    if sort == SORT_MATURITY:
        return by_score(systems, lambda system: ratings.get(system.id), descending=descending)
    return systems[::-1] if descending else systems


@dataclass(frozen=True)
class Gap:
    reason: Reason
    href: str = ""
    """Wo es sich beheben oder ansehen lässt; leer, wenn die Person dort nichts sieht."""


@dataclass(frozen=True)
class ServerRating:
    """Reifegrad auf der Seite eines Servers."""

    rating: Rating
    gaps: list[Gap]
    skipped: list[Reason]


ANCHORS = {
    INVENTORY: "#abfrage",
    PATCH: "#patch-stand",
    SUPPORT: "#pruefungen",
    RUNTIMES: "#laufzeiten",
    DISK: "#disks",
    CERTIFICATES: "#certificates",
    DEFENDER: "#pruefungen",
}


def server_rating(
    ctx: SystemsContext,
    request: Request,
    system: SystemRecord,
    findings: Findings,
    health: Health,
    *,
    has_vulnerability_tab: bool,
) -> ServerRating:
    """Dieselbe Bewertung wie in der Liste, dazu Gründe und Ziele für die angemeldete Person."""
    sid = system.id
    state = ctx.inventory.states().get(sid)
    failed = state is not None and state.failed and system.inventory == INVENTORY_AUTO
    disk = system.fullest_disk
    full = disk is not None and disk.used_percent >= DISK_FULL_PERCENT
    warn_days = ctx.health.settings.forecast_warn_days
    counts = ctx.vulnerability_counts() if ctx.vulnerability_counts else None
    sources = ctx.akte.maturity
    rating = rate(
        system,
        Inputs(
            health={sid: health},
            findings={sid: findings},
            failed_ids={sid} if failed else set(),
            full_ids={sid} if full else set(),
            filling_ids={sid} if health.filling(warn_days) else set(),
            vulnerabilities=counts,
            details=MaturityStore(ctx.repository.database).details(sid),
            documented=sources.documented() if sources.documented is not None else None,
        ),
    )
    sees_vulnerabilities = sees(request, VULNERABILITIES_APP)
    facts = Facts(
        findings,
        health,
        inventory_error=state.reason_title if state is not None and failed else "",
        disk_full=full,
        forecast_warn_days=warn_days,
        severities=(counts or {}).get(sid, {}) if sees_vulnerabilities else None,
    )

    def target(key: str) -> str:
        if key == SERVICES:
            return "#services" if findings.stopped_services else "#aufgaben"
        if key == OWNER:
            return f"{PREFIX}/systems/{sid}/edit" if can_write(request) else "#angaben"
        if key == VULNERABILITIES:
            if has_vulnerability_tab:
                return "#schwachstellen"
            query = urlencode({"q": system.name})
            return f"/{VULNERABILITIES_APP}/findings?{query}" if sees_vulnerabilities else ""
        if key == DOCUMENTATION:
            if may_write_in(request, DOCS_APP):
                query = urlencode({"name": system.name, "verweis": f"systems/{sid}"})
                return f"/{DOCS_APP}/new?{query}"
            return f"/{DOCS_APP}/" if sees(request, DOCS_APP) else ""
        return ANCHORS.get(key, "")

    return ServerRating(
        rating,
        [Gap(reason, target(reason.key)) for reason in failed_reasons(rating, facts)],
        skipped_reasons(rating),
    )
