"""SAP: Endpunkte der API (seit 3.13.0). Das Skript hana-abfrage.py meldet hier."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ..apiformat import read_json_body
from ..db import utc_now
from .config import SapSettings
from .report import MAX_BYTES, ReportError, parse_report
from .repository import SapRepository

logger = logging.getLogger("infraportal.sap.api")
_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"description": "Token fehlt oder ist falsch"},
    403: {"description": "Dieses Token darf nur lesen"},
    404: {"description": "API aus (kein Token konfiguriert)"},
    429: {"description": "Zu viele Fehlversuche von dieser Adresse"},
}


class SapStoredModel(BaseModel):
    stored: int = Field(description="Übernommene Datenbanken")
    interval_minutes: int = Field(description="Abstand, in dem das Portal Berichte erwartet")


class DatabaseModel(BaseModel):
    sid: str
    label: str = Field(description="Name der Datenbank in der Konfiguration des Skripts")
    kind: str = Field(description="system oder tenant")
    host: str
    version: str
    level: str = Field(description="ok, warn, bad, stale oder none")
    reachable: bool
    reported_at: datetime
    active: str = Field(description="ACTIVE_STATUS der Datenbank, z. B. YES; leer ohne Wert")
    blocked_transactions: int | None
    table_locks: int | None
    open_alerts: int
    problems: list[str] = Field(description="Was nicht in Ordnung ist, je Prüfung ein Text")


def create_write_router(repository: SapRepository, settings: SapSettings) -> APIRouter:
    router = APIRouter()

    @router.post(
        "/report",
        response_model=SapStoredModel,
        summary="Zustand von HANA-Datenbanken melden",
        description=(
            "Seit 3.13.0. Bericht des Skripts hana-abfrage.py: collector, script_version und "
            "databases; je Datenbank label, sid, kind (system oder tenant), method und queries "
            "mit rows oder error je Abfrage. Legt SAP-System und Datenbank beim ersten Bericht "
            "an und ersetzt sonst den Stand. Höchstens 2 MB und 200 Datenbanken. "
            "Braucht ein Token mit Schreibrecht."
        ),
        responses={
            **_RESPONSES,
            413: {"description": "Bericht zu groß"},
            422: {"description": "Bericht ungültig; detail nennt das Feld"},
        },
    )
    async def report(request: Request) -> SapStoredModel:
        payload = await read_json_body(request, MAX_BYTES, too_large="Bericht zu groß")
        try:
            parsed = await run_in_threadpool(parse_report, payload)
        except ReportError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        stored = await run_in_threadpool(repository.store, parsed, None, settings.team_rules)
        sids = sorted({item.sid for item in parsed.databases})
        await run_in_threadpool(repository.record_day, sids, settings)
        down = [item.label for item in parsed.databases if not item.reachable]
        if down:
            logger.info("SAP-Bericht von %s: nicht erreichbar %s", parsed.collector, down)
        return SapStoredModel(stored=stored, interval_minutes=settings.interval_minutes)

    return router


def create_read_router(repository: SapRepository, settings: SapSettings) -> APIRouter:
    router = APIRouter()

    @router.get(
        "/databases",
        response_model=list[DatabaseModel],
        summary="HANA-Datenbanken mit ihrem Zustand",
        description="Seit 3.13.0. Eine Zeile je Datenbank, wie die Übersicht der Anwendung SAP.",
        responses=_RESPONSES,
    )
    def databases() -> list[DatabaseModel]:
        now = utc_now()
        return [
            DatabaseModel(
                sid=system.sid,
                label=database.label,
                kind=database.kind,
                host=database.host,
                version=database.version,
                level=database.level(now, settings),
                reachable=database.reachable,
                reported_at=database.reported_at,
                active=database.active,
                blocked_transactions=database.blocked,
                table_locks=database.locks,
                open_alerts=len(database.alerts),
                problems=[f"{c.title}: {c.text}" for c in database.problems(now, settings)],
            )
            for system in repository.systems()
            for database in system.databases
        ]

    return router
