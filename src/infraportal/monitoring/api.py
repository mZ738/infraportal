"""Monitoring: Endpunkte für Zulieferer (/api/v1/systems/checks und /heartbeat, seit 3.10.0).

Unter dem Pfad der Systeme, weil dieselben Skripte sie rufen, die auch Meldungen senden; beide
brauchen ein Token mit Schreibrecht für Systeme. Seit 3.42.0 dazu die Push-Prüfungen unter
/api/v1/monitoring/checks.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ..apiformat import read_json_body
from ..config import Settings
from ..db import Database, utc_now
from ..systems.repositories import SystemRepository
from ..team_term import TERM
from .external import ExternalProbes, HeartbeatError, clean_collector
from .probes import ProbeRepository
from .pushchecks import MAX_BYTES as MAX_PUSH_BYTES
from .pushchecks import STATUS_OK, PushCheckRepository, parse_checks

logger = logging.getLogger("infraportal.monitoring.api")
MAX_HEARTBEAT_BYTES = 1024 * 1024
_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"description": "Token fehlt oder ist falsch"},
    403: {"description": "Dieses Token darf nur lesen"},
    404: {"description": "API aus (kein Token konfiguriert)"},
    429: {"description": "Zu viele Fehlversuche von dieser Adresse"},
}


class JobModel(BaseModel):
    check: str = Field(description="heartbeat, port, http oder ping")
    kind: str = Field(description="tcp, http oder icmp")
    target: str = Field(description="Name:Port (tcp), Adresse (http) oder Name (icmp)")
    probe: str = Field(description="Name der Prüfung; unverändert im Ergebnis zurückgeben")
    keyword: str = Field(description="Nur http: Text, der in der Antwort stehen muss; sonst leer")
    status_codes: str = Field(
        "",
        description="Nur http (seit 3.64.0): erwartete Statuscodes wie 200,401 oder 2xx,301;"
        " leer heißt 2xx",
    )
    absent: str = Field(
        "", description="Nur http (seit 3.64.0): Text, der nicht in der Antwort stehen darf"
    )
    follow_redirects: bool = Field(
        True, description="Nur http (seit 3.64.0): Weiterleitungen folgen (Vorgabe ja)"
    )
    verify_tls: bool = Field(
        True, description="Nur http (seit 3.64.0): Zertifikat prüfen (Vorgabe ja)"
    )


class ServerJobsModel(BaseModel):
    server: str = Field(description="Name des Servers; unverändert im Ergebnis zurückgeben")
    jobs: list[JobModel]


class JobsModel(BaseModel):
    collector: str = Field(description="Name des Zulieferers, wie das Portal ihn führt")
    interval_seconds: int = Field(description="Abstand, in dem das Portal Ergebnisse erwartet")
    servers: list[ServerJobsModel]


class HeartbeatResultModel(BaseModel):
    stored: int = Field(description="Übernommene Ergebnisse")
    unknown: int = Field(description="Ergebnisse für Server, die nicht auf „extern“ stehen")


def create_heartbeat_router(database: Database, settings: Settings) -> APIRouter:
    router = APIRouter()
    external = ExternalProbes(database, settings.monitoring.collector_stale_seconds)
    probes = ProbeRepository(database)
    systems = SystemRepository(database)

    @router.get(
        "/checks",
        response_model=JobsModel,
        summary="Prüfaufträge eines Zulieferers holen",
        description=(
            "Seit 3.10.0. Für die Server mit Inventarisierung „extern“, die dieser Zulieferer "
            "prüft oder die noch keinem gehören: Heartbeat (Port der Abfrage) und die im Portal "
            "eingetragenen Prüfungen. Enthält nur Ziele, keine Zugangsdaten. "
            "Braucht ein Token mit Schreibrecht."
        ),
        responses={**_RESPONSES, 422: {"description": "collector fehlt oder ist kein Name"}},
    )
    def checks(
        collector: str = Query(description="Name des meldenden Rechners, am besten der FQDN"),
    ) -> JobsModel:
        try:
            name = clean_collector(collector)
        except HeartbeatError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        found = external.jobs(
            name,
            systems.list_systems(),
            probes.all(),
            probes.methods(),
            winrm_port=settings.inventory.port,
            ssh_port=settings.inventory.ssh_port,
        )
        return JobsModel(
            collector=name,
            interval_seconds=60,
            servers=[
                ServerJobsModel(
                    server=item.server,
                    jobs=[
                        JobModel(
                            check=job.check,
                            kind=job.kind,
                            target=job.target,
                            probe=job.probe,
                            keyword=job.keyword,
                            status_codes=job.options.status_codes,
                            absent=job.options.absent,
                            follow_redirects=job.options.follow_redirects,
                            verify_tls=job.options.verify_tls,
                        )
                        for job in item.jobs
                    ],
                )
                for item in found
            ],
        )

    @router.post(
        "/heartbeat",
        response_model=HeartbeatResultModel,
        summary="Ergebnisse eines Heartbeat-Laufs melden",
        description=(
            "Seit 3.10.0. JSON mit collector und results; je Ergebnis server, check, probe, "
            "success und wahlweise duration_seconds. Jeder Aufruf ist zugleich das Lebenszeichen "
            "des Zulieferers. Höchstens 1 MB und 5000 Ergebnisse. "
            "Braucht ein Token mit Schreibrecht."
        ),
        responses={
            **_RESPONSES,
            413: {"description": "Meldung zu groß"},
            422: {"description": "Meldung ungültig; detail nennt das Feld"},
        },
    )
    async def heartbeat(request: Request) -> HeartbeatResultModel:
        payload = await read_json_body(request, MAX_HEARTBEAT_BYTES, too_large="Meldung zu groß")
        if not isinstance(payload, dict):
            raise HTTPException(status_code=422, detail="Objekt erwartet")
        try:
            name = clean_collector(payload.get("collector"))
            stored, unknown = await run_in_threadpool(external.store, name, payload.get("results"))
        except HeartbeatError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if unknown:
            logger.info("Heartbeat von %s: %d übernommen, %d unbekannt", name, stored, unknown)
        return HeartbeatResultModel(stored=stored, unknown=unknown)

    return router


class PushResultModel(BaseModel):
    added: int = Field(description="Mit dieser Meldung neu angelegte Prüfungen")
    updated: int = Field(description="Aktualisierte Prüfungen")
    default_interval_minutes: int = Field(
        description="Erwarteter Abstand für Prüfungen ohne eigenes interval_minutes"
    )


class PushCheckModel(BaseModel):
    name: str
    status: str = Field(description="Gemeldeter Stand: ok, warning oder critical")
    state: str = Field(description="Stand jetzt: wie status oder stale (Meldung bleibt aus)")
    message: str
    collector: str
    reported_at: datetime
    status_since: datetime = Field(description="Seit wann der gemeldete Stand gilt")
    interval_minutes: int = Field(description="Erwarteter Abstand (eigener oder Vorgabe)")
    team: str = Field(description="{TERM.one} (seit 3.45.0), leer wenn keins zugeordnet ist")


def create_push_router(database: Database, settings: Settings) -> APIRouter:
    """Seit 3.42.0: Push-Prüfungen (pushchecks.py). Schreiben mit einem API-Token für Monitoring."""
    router = APIRouter()
    repository = PushCheckRepository(database)

    @router.post(
        "/checks",
        response_model=PushResultModel,
        summary="Stand von Prüfungen melden",
        description=(
            "Seit 3.42.0. JSON mit collector (Name des meldenden Rechners) und checks; je Prüfung "
            "name (Schlüssel, höchstens 200 Zeichen), status (ok, warning oder critical), "
            "wahlweise message (höchstens 500 Zeichen), interval_minutes (erwarteter Abstand "
            "bis zur nächsten Meldung; sonst die Vorgabe unter Verwaltung) und seit 3.45.0 team "
            f"({TERM.one}, höchstens 200 Zeichen; gilt bei jeder Meldung, ohne team greifen beim "
            "Anlegen die Zuordnungsregeln unter Verwaltung). Legt eine Prüfung "
            "beim ersten Mal an. warning und critical sind Alarme; bleibt die Meldung das "
            "Anderthalbfache des Abstands aus, gilt die Prüfung als veraltet (Alarm). Höchstens "
            "1 MB und 500 Prüfungen. Braucht ein Token mit Schreibrecht."
        ),
        responses={
            **_RESPONSES,
            413: {"description": "Meldung zu groß"},
            422: {"description": "Meldung ungültig; detail nennt das Feld"},
        },
    )
    async def push(request: Request) -> PushResultModel:
        payload = await read_json_body(request, MAX_PUSH_BYTES, too_large="Meldung zu groß")
        try:
            collector, checks = await run_in_threadpool(parse_checks, payload)
        except HeartbeatError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        added, updated = await run_in_threadpool(
            repository.store, collector, checks, None, settings.monitoring.push_team_rules
        )
        bad = [check.name for check in checks if check.status != STATUS_OK]
        if bad or added:
            logger.info(
                "Gemeldete Prüfungen von %s: %d neu, %d aktualisiert, mit Befund %s",
                collector,
                added,
                updated,
                bad,
            )
        return PushResultModel(
            added=added,
            updated=updated,
            default_interval_minutes=settings.monitoring.push_interval_minutes,
        )

    return router


def create_push_read_router(database: Database, settings: Settings) -> APIRouter:
    router = APIRouter()
    repository = PushCheckRepository(database)
    default_minutes = settings.monitoring.push_interval_minutes

    @router.get(
        "/checks",
        response_model=list[PushCheckModel],
        summary="Gemeldete Prüfungen mit ihrem Stand",
        description="Seit 3.42.0. Eine Zeile je Prüfung, wie die Seite „Gemeldete Prüfungen“.",
        responses=_RESPONSES,
    )
    def checks() -> list[PushCheckModel]:
        now = utc_now()
        return [
            PushCheckModel(
                name=check.name,
                status=check.status,
                state=check.state(now, default_minutes),
                message=check.message,
                collector=check.collector,
                reported_at=check.reported_at,
                status_since=check.status_since,
                interval_minutes=check.expected_minutes(default_minutes),
                team=check.team,
            )
            for check in repository.all()
        ]

    return router
