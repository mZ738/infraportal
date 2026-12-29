"""SAP: Softwarestand der Systeme im Vergleich, als Seite und als CSV."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, Response

from ... import csvexport
from ...ui.kit import SessionDep
from ..software import RIGHT, Column, Row, columns, compare
from .context import SapContext

ONLY_DIFFERENT = "abweichungen"


def create_router(ctx: SapContext) -> APIRouter:
    router = APIRouter()
    repository, render = ctx.repository, ctx.render

    def compared(wanted: Sequence[str], only: str) -> tuple[list[str], list[Column], list[Row]]:
        """(alle Systeme, verglichene Datenbanken, Zeilen); ohne Auswahl alle Systeme."""
        systems = repository.systems()
        names = {sid.upper() for sid in wanted}
        chosen = [system for system in systems if system.sid in names] or systems
        found = columns(chosen)
        rows = compare(found)
        if only == ONLY_DIFFERENT:
            rows = [row for row in rows if row.differs]
        return [system.sid for system in systems], found, rows

    @router.get("/softwarestand", response_class=HTMLResponse)
    def page(
        request: Request,
        session: SessionDep,
        system: Annotated[list[str] | None, Query(max_length=500)] = None,
        nur: str = "",
    ) -> Response:
        choices, found, rows = compared(system or [], nur)
        shown = list(dict.fromkeys(column.sid for column in found))
        filters = [("system", sid) for sid in shown] if len(shown) < len(choices) else []
        if nur == ONLY_DIFFERENT:
            filters.append(("nur", ONLY_DIFFERENT))
        return render(
            request,
            "software.html",
            session,
            choices=choices,
            shown=shown,
            columns=found,
            rows=rows,
            only=nur == ONLY_DIFFERENT,
            filters=filters,
            right=RIGHT,
        )

    @router.get("/softwarestand.csv")
    def export(
        _: SessionDep,
        system: Annotated[list[str] | None, Query(max_length=500)] = None,
        nur: str = "",
    ) -> Response:
        _choices, found, rows = compared(system or [], nur)
        header = ["Komponente", "Abweichung"]
        for column in found:
            header += [f"{column.title} Release", f"{column.title} Support Package"]
        return csvexport.response(
            "sap-softwarestand.csv",
            header,
            (
                [
                    row.component,
                    "ja" if row.differs else "nein",
                    *(
                        value
                        for cell in row.cells
                        for value in (cell.text if cell.known else "nicht gelesen", cell.package)
                    ),
                ]
                for row in rows
            ),
        )

    return router
