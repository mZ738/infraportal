"""Adressen, die bis 4.x ``sachgebiet`` hießen, führen auf ihre heutige (seit 5.0.0).

Sie stehen in Lesezeichen, und beim Update offene Formulare senden noch dorthin. 308 behält
Methode und Inhalt der Anfrage. Als Middleware statt als Routen: eine Stelle für das Portal und
die Anwendungen, und Anmeldung, Rolle und CSRF-Token prüft wie immer das Ziel.
"""

from __future__ import annotations

import re

from starlette.datastructures import URL
from starlette.responses import RedirectResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from ..config import ADWATCH_APP, MONITORING_APP

_FIXED = {
    "/admin/sachgebiete": "/admin/teams",
    "/admin/sachgebiet": "/admin/team",
    "/admin/sachgebiet/regeln": "/admin/team/regeln",
    "/admin/sachgebiet/zuordnen": "/admin/team/zuordnen",
    "/admin/sachgebiet/standard": "/admin/team/standard",
    "/admin/sachgebiet/standard/anwenden": "/admin/team/standard/anwenden",
    "/account/sachgebiet/anfragen": "/account/team/anfragen",
    "/account/sachgebiet/zurueckziehen": "/account/team/zurueckziehen",
}
_NUMBERED = re.compile(
    rf"(/{ADWATCH_APP}/gruppen/[0-9]{{1,9}}|/{MONITORING_APP}/push/[0-9]{{1,9}})/sachgebiet"
)


def new_address(path: str) -> str | None:
    """Der heutige Pfad zu einem alten, sonst None. Das Ziel besteht nur aus festem Text und
    Ziffern, führt also nie aus dem Portal hinaus."""
    if path in _FIXED:
        return _FIXED[path]
    numbered = _NUMBERED.fullmatch(path)
    return f"{numbered.group(1)}/team" if numbered else None


class OldAddresses:
    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        target = new_address(scope["path"]) if scope["type"] == "http" else None
        if target is None:
            await self._app(scope, receive, send)
            return
        query = scope.get("query_string", b"").decode("latin-1")
        address = str(URL(target).replace(query=query)) if query else target
        await RedirectResponse(address, status_code=308)(scope, receive, send)
