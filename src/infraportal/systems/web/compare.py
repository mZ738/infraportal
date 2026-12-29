"""Server / Systeme: zwei Server vergleichen (``/vergleich``) und der Export dazu."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import csvexport
from ...hostnames import short_name
from ...paging import page_url, paginate
from ...ui.kit import SessionDep
from ..compare import (
    AREA_TITLES,
    DIFFERENT,
    ONLY_LEFT,
    ONLY_RIGHT,
    SAME,
    UNKNOWN,
    Area,
    Side,
    compare,
)
from ..models import SystemRecord
from .common import PAGE_SIZE, PREFIX
from .context import SystemsContext

ALL_SERVICES = "alle"
"""Wert von ``dienste``, wie auf der Seite eines Servers."""


def _kind_titles(left: SystemRecord, right: SystemRecord) -> dict[str, str]:
    """Die Art eines Unterschieds als Text, mit Kurznamen, solange sie eindeutig sind."""
    one, two = short_name(left.name), short_name(right.name)
    if one == two:
        one, two = left.name, right.name
    return {
        DIFFERENT: "unterschiedlich",
        ONLY_LEFT: f"nur auf {one}",
        ONLY_RIGHT: f"nur auf {two}",
        UNKNOWN: "nicht vergleichbar",
        SAME: "gleich",
    }


def create_router(ctx: SystemsContext) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository

    def chosen(raw: str) -> SystemRecord | None:
        """Server zur Nummer aus der Adresse; leer = noch nicht gewählt, unbekannt = 404. Einen
        Server eines fremden Sachgebiets findet ``load`` nicht."""
        text = raw.strip()
        if not text:
            return None
        if not (text.isascii() and text.isdigit() and len(text) <= 9):
            raise StarletteHTTPException(status_code=404)
        return ctx.load(int(text))

    def side(system: SystemRecord, scanned: bool) -> Side:
        return Side(
            system,
            software=repository.software(system.id),
            services=repository.services(system.id),
            patches=repository.patches(system.id),
            runtimes=repository.runtimes(system.id).get(system.id, []),
            runtimes_read=scanned,
        )

    def areas_of(left: SystemRecord, right: SystemRecord, services: str) -> list[Area]:
        scans = repository.runtime_scans()
        return compare(
            side(left, left.id in scans),
            side(right, right.id in scans),
            windows_services=services == ALL_SERVICES,
        )

    def query_of(left: SystemRecord, right: SystemRecord, same: bool, services: str) -> dict:
        parts = {
            "links": str(left.id),
            "rechts": str(right.id),
            "gleiche": "1" if same else "",
            "dienste": services if services == ALL_SERVICES else "",
        }
        return {key: value for key, value in parts.items() if value}

    @router.get("/vergleich", response_class=HTMLResponse)
    def compare_page(
        request: Request,
        session: SessionDep,
        links: str = "",
        rechts: str = "",
        gleiche: str = "",
        dienste: str = "",
        bereich: str = "",
        page: str = "1",
    ) -> Response:
        left, right = chosen(links), chosen(rechts)
        same = gleiche == "1"
        context: dict[str, Any] = {
            "left": left,
            "right": right,
            "same": same,
            "all_services": dienste == ALL_SERVICES,
            "options": sorted(repository.names(), key=lambda item: item[1].casefold()),
            "identical": left is not None and right is not None and left.id == right.id,
            "areas": [],
        }
        if left is not None and right is not None and left.id != right.id:
            query = query_of(left, right, same, dienste)
            shown = []
            for area in areas_of(left, right, dienste):
                rows = area.shown(same)
                # Je Seite blättert ein Bereich; die anderen beginnen vorn.
                current = paginate(len(rows), page if bereich == area.key else 1, PAGE_SIZE)

                def url(number: int, key: str = area.key) -> str:
                    return page_url({**query, "bereich": key}, number) + f"#{key}"

                shown.append((area, rows[current.start : current.end], current, url))
            context |= {
                "areas": shown,
                "active": bereich if bereich in AREA_TITLES else "",
                "kind_titles": _kind_titles(left, right),
                "environments": repository.environments(),
                "mixed": left.os_family != right.os_family,
                "export_url": "vergleich.csv?" + urlencode(query),
                "swap_url": "vergleich?" + urlencode(query_of(right, left, same, dienste)),
            }
        return ctx.render(request, "compare.html", session, **context)

    @router.get("/vergleich.csv")
    def compare_export(
        _: SessionDep, links: str = "", rechts: str = "", gleiche: str = "", dienste: str = ""
    ) -> Response:
        left, right = chosen(links), chosen(rechts)
        if left is None or right is None or left.id == right.id:
            # Ohne zwei Server gibt es nichts auszugeben; die Seite sagt, was fehlt.
            query = {k: v for k, v in (("links", links), ("rechts", rechts)) if v.strip()}
            target = f"{PREFIX}/vergleich" + (f"?{urlencode(query)}" if query else "")
            return RedirectResponse(target, status_code=303)
        titles = _kind_titles(left, right)

        def reported(system: SystemRecord) -> str:
            return ctx.local_datetime(system.last_report_at) if system.has_report else "noch keine"

        rows: list[tuple[str, ...]] = [
            ("Letzte Meldung", "", reported(left), reported(right), "", "")
        ]
        for area in areas_of(left, right, dienste):
            if area.problem:
                state = (area.left_state, area.right_state)
                rows.append((area.title, "", *state, "kein Vergleich", area.problem))
            rows += [
                (area.title, row.name, row.left, row.right, titles[row.kind], row.detail)
                for row in area.shown(gleiche == "1")
            ]
        return csvexport.response(
            "server-vergleich.csv",
            ("Bereich", "Eintrag", left.name, right.name, "Unterschied", "Einzelheiten"),
            rows,
        )

    return router
