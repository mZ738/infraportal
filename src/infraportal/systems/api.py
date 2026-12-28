"""Systeme: Endpunkte der zentralen API (/api/v1/systems/…)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .. import hostnames
from ..apiformat import read_json_body
from ..config import SYSTEMS_APP
from ..db import utc_now
from .models import Report
from .report_parse import ReportError, parse_report, parse_state
from .repositories import SystemRepository

if TYPE_CHECKING:
    from .web.common import ListView

logger = logging.getLogger(__name__)
MAX_REPORT_BYTES = 1_048_576
# Wie die Liste im Portal (systems/web/common.py): ab so vielen Tagen gilt eine Meldung als alt.
STALE_DAYS = 7


class ReportResultModel(BaseModel):
    id: int = Field(description="Nummer des Systems im Portal")
    name: str = Field(description="Name des Systems")
    created: bool = Field(description="true bei der ersten Meldung dieses Systems")
    changes: int = Field(description="Zahl der Änderungen gegenüber der vorigen Meldung")
    software: int = Field(description="Zahl der gemeldeten Anwendungen")


class DiskItem(BaseModel):
    name: str = Field(description="Laufwerk, z. B. C:")
    size_bytes: int = Field(description="Größe in Byte")
    free_bytes: int = Field(description="Frei in Byte")
    used_percent: int = Field(description="Belegt in Prozent")


class FolderItem(BaseModel):
    path: str = Field(description="Ordner, z. B. C:\\Temp")
    exists: bool = Field(description="false: Den Ordner gibt es auf dem Server nicht")
    size_bytes: int = Field(description="Größe aller Dateien samt Unterordnern in Byte")
    file_count: int = Field(description="Zahl der Dateien")
    complete: bool = Field(
        description="false: Ein Teil war nicht lesbar oder die Zeit lief ab; Mindestwert"
    )
    reason: str = Field(
        description="Wenn nicht vollständig: time oder access; leer = unbekannt (seit 2.12.0)"
    )


class SystemItem(BaseModel):
    id: int = Field(description="Nummer des Systems im Portal")
    name: str = Field(description="Name des Systems (FQDN)")
    fqdn: str = Field(description="Vollständiger Name laut Meldung")
    inventory: str = Field(description="Inventarisierung: auto, extern oder none")
    os_family: str = Field(description="windows, linux oder other")
    os_name: str = Field(description="Betriebssystem")
    os_version: str = Field(description="Version des Betriebssystems")
    os_build: str = Field(description="Build")
    last_boot: datetime | None = Field(description="Letzter Neustart (UTC)")
    last_update: str = Field(description="Datum des zuletzt installierten Updates")
    addresses: list[str] = Field(description="IP-Adressen, mit Präfixlänge wenn gemeldet")
    networks: list[str] = Field(description="Netze in CIDR-Schreibweise")
    software_count: int = Field(description="Zahl der installierten Anwendungen")
    os_revision: str = Field(description="Revision des Betriebssystems (Patchstand), z. B. 32230")
    os_display_version: str = Field(description="Version laut Windows, z. B. 24H2")
    reboot_pending: bool | None = Field(description="Neustart ausstehend; null = unbekannt")
    cpu_name: str = Field(description="Prozessor")
    cpu_cores: int | None = Field(description="Kerne; null = unbekannt")
    cpu_logical: int | None = Field(description="Logische Prozessoren")
    memory_bytes: int | None = Field(description="Arbeitsspeicher in Byte")
    disks: list[DiskItem] = Field(description="Feste Laufwerke mit Größe und freiem Platz")
    folders: list[FolderItem] = Field(description="Größe ausgewählter Ordner (seit 2.11.0)")
    first_report_at: datetime = Field(description="Erste Meldung (UTC)")
    last_report_at: datetime = Field(description="Letzte Meldung (UTC)")
    tenants: list[str] = Field(
        default_factory=list,
        description="Mandanten, wie am Server eingetragen (seit 3.42.0; nur lesend)",
    )


class HealthItem(BaseModel):
    id: int = Field(description="Nummer des Systems im Portal")
    name: str = Field(description="Name des Systems (FQDN)")
    url: str | None = Field(description="Seite des Servers im Portal; null ohne BASE_URL")
    os: str = Field(description="Betriebssystem mit Version")
    build: str = Field(description="Build mit Revision, z. B. 26100.32230")
    inventory: str = Field(description="Inventarisierung: auto, extern oder none")
    inventory_title: str = Field(description="Inventarisierung in Worten")
    has_report: bool = Field(description="false: Der Server hat noch keine Daten geliefert")
    last_report_at: datetime | None = Field(description="Letzte Meldung (UTC); null ohne Daten")
    report_age_days: int | None = Field(description="Tage seit der letzten Meldung")
    stale: bool = Field(description="Die letzte Meldung ist älter als die Frist des Portals")
    last_boot: datetime | None = Field(description="Letzter Neustart (UTC)")
    uptime_days: int | None = Field(description="Tage seit dem letzten Neustart")
    last_update: str = Field(description="Datum des zuletzt installierten Updates")
    patch_state: str = Field(
        description="missing, reboot, pending (seit 3.59.0: Updates offen), current oder unknown"
    )
    patch_title: str = Field(description="Patch-Stand in Worten")
    patch_reasons: str = Field(description="Begründung des Patch-Stands")
    reboot_pending: bool = Field(description="Neustart ausstehend")
    disk: str = Field(description="Das vollste Laufwerk; leer ohne Laufwerke")
    disk_used_percent: int | None = Field(description="Belegung des vollsten Laufwerks")
    disk_full: bool = Field(description="Ein Laufwerk ist über der Schwelle des Portals belegt")
    forecast_disk: str = Field(description="Das Laufwerk, das zuerst voll ist; leer ohne Prognose")
    forecast_days: int | None = Field(description="Tage, bis dieses Laufwerk voll ist")
    disk_filling: bool = Field(description="Ein Laufwerk ist innerhalb der Warnfrist voll")
    inventory_result: str = Field(description="Letzte Abfrage durch das Portal: ok, failed, leer")
    inventory_error: str = Field(description="Grund einer fehlgeschlagenen Abfrage")
    inventory_failed: bool = Field(description="Die letzte Abfrage durch das Portal schlug fehl")
    service_stopped: bool = Field(
        description="Ein Dienst mit Start „automatisch“ steht (ohne Windows-Dienste; seit 2.15.0)"
    )
    stopped_services: str = Field(description="Diese Dienste, durch Komma getrennt")
    support_end: date | None = Field(
        description="Letzter Patchday des Betriebssystems; null = nicht bekannt (seit 2.15.0)"
    )
    support_state: str = Field(description="ended, ending, ok oder leer (nicht bekannt)")
    support_flag: bool = Field(description="Support beendet oder endet innerhalb der Warnfrist")
    cert_expiring: bool = Field(
        description="Ein Zertifikat mit privatem Schlüssel läuft in höchstens 30 Tagen ab"
        " (ohne selbstsignierte; seit 2.15.0)"
    )
    task_failed: bool = Field(description="Eine geplante Aufgabe endete mit Fehler (seit 2.15.0)")
    failed_tasks: str = Field(description="Diese Aufgaben (Pfad), durch Komma getrennt")
    unexpected_restarts: int = Field(
        description="Unerwartete Neustarts in 7 Tagen (Ereignis 41 und 6008; seit 2.15.0)"
    )
    defender_problem: bool = Field(
        description="Defender: Echtzeitschutz aus oder Signaturen zu alt (seit 2.15.0)"
    )
    defender_issues: str = Field(description="Gründe für defender_problem")
    attention: bool = Field(description="true, wenn eines der Kennzeichen gesetzt ist")
    issues: str = Field(description="Die gesetzten Kennzeichen in Worten, durch Komma getrennt")


class DiskRow(BaseModel):
    system_id: int = Field(description="Nummer des Systems im Portal")
    system: str = Field(description="Name des Systems")
    disk: str = Field(description="Laufwerk, z. B. C:")
    size_bytes: int = Field(description="Größe in Byte")
    free_bytes: int = Field(description="Frei in Byte")
    used_bytes: int = Field(description="Belegt in Byte")
    used_percent: int = Field(description="Belegt in Prozent")
    forecast_days: int | None = Field(description="Tage, bis das Laufwerk voll ist; null = keine")
    growth_bytes_per_day: int = Field(description="Wachstum der Belegung in Byte je Tag")
    forecast_uncertain: bool = Field(description="Die Messpunkte streuen; nur ein Anhalt")
    forecast_note: str = Field(description="Warum es keine Prognose gibt; sonst leer")


class DiskSampleRow(BaseModel):
    at: datetime = Field(description="Zeitpunkt der Messung (UTC)")
    system: str = Field(description="Name des Systems")
    disk: str = Field(description="Laufwerk")
    series: str = Field(description="System und Laufwerk, als Name einer Kurve")
    size_bytes: int = Field(description="Größe in Byte")
    used_bytes: int = Field(description="Belegt in Byte")
    used_percent: float = Field(description="Belegt in Prozent, eine Nachkommastelle")


class FolderRow(BaseModel):
    system_id: int = Field(description="Nummer des Systems im Portal")
    system: str = Field(description="Name des Systems")
    path: str = Field(description="Ordner")
    exists: bool = Field(description="false: Den Ordner gibt es auf dem Server nicht")
    size_bytes: int = Field(description="Größe aller Dateien samt Unterordnern in Byte")
    file_count: int = Field(description="Zahl der Dateien")
    complete: bool = Field(description="false: Mindestwert (Zeit abgelaufen oder nicht lesbar)")
    reason: str = Field(description="Wenn nicht vollständig: time oder access")


MAX_HISTORY_ROWS = 20000
MAX_EPOCH_MS = 253_402_300_799_000  # Ende des Jahres 9999
ISSUE_TITLES = {
    "patch": "Patchday fehlt",
    "reboot": "Neustart ausstehend",
    "disk_full": "Laufwerk voll",
    "disk_filling": "Laufwerk läuft voll",
    "inventory": "Abfrage fehlgeschlagen",
    "stale": "Meldung veraltet",
    "service": "Dienst steht",
    "support": "Support-Ende",
    "cert_expiring": "Zertifikat läuft ab",
    "task": "Geplante Aufgabe fehlgeschlagen",
    "restart": "Unerwarteter Neustart",
    "defender": "Defender",
}


def health_items(view: ListView, now: datetime, base_url: str | None) -> list[HealthItem]:
    """Zustand je Server aus derselben Auswertung, die die Liste im Portal zeigt."""
    items = []
    for system in view.systems:
        health = view.health.get(system.id)
        state = view.states.get(system.id)
        fullest = system.fullest_disk
        soonest = health.soonest if health else None
        age = max(0, (now - system.last_report_at).days) if system.has_report else None
        flags = {
            "patch": system.id in view.missing_ids,
            "reboot": bool(system.reboot_pending),
            "disk_full": system.id in view.full_ids,
            "disk_filling": system.id in view.filling_ids,
            "inventory": system.id in view.failed_ids,
            "stale": age is not None and age >= STALE_DAYS,
        }
        found = view.findings.get(system.id)
        if found is not None:
            flags.update(
                service=bool(found.stopped_services),
                support=found.support_flag,
                cert_expiring=bool(found.expiring_certificates),
                task=bool(found.failed_tasks),
                restart=bool(found.restarts),
                defender=bool(found.defender_problems),
            )
        patch = health.patch if health else None
        items.append(
            HealthItem(
                id=system.id,
                name=system.name,
                url=f"{base_url}/{SYSTEMS_APP}/systems/{system.id}" if base_url else None,
                os=system.os_label if system.has_report else "",
                build=system.build_label,
                inventory=system.inventory,
                inventory_title=system.inventory_title,
                has_report=system.has_report,
                last_report_at=system.last_report_at if system.has_report else None,
                report_age_days=age,
                stale=flags["stale"],
                last_boot=system.last_boot,
                uptime_days=patch.uptime_days if patch else None,
                last_update=system.last_update,
                patch_state=patch.state if patch else "unknown",
                patch_title=patch.title if patch else "",
                patch_reasons=" ".join(patch.reasons) if patch else "",
                reboot_pending=flags["reboot"],
                disk=fullest.name if fullest else "",
                disk_used_percent=fullest.used_percent if fullest else None,
                disk_full=flags["disk_full"],
                forecast_disk=soonest[0] if soonest else "",
                forecast_days=soonest[1].days if soonest else None,
                disk_filling=flags["disk_filling"],
                inventory_result=state.result if state else "",
                inventory_error=state.error if state and state.failed else "",
                inventory_failed=flags["inventory"],
                service_stopped=flags.get("service", False),
                stopped_services=", ".join(s.name for s in found.stopped_services) if found else "",
                support_end=found.support.ends if found and found.support else None,
                support_state=found.support_state if found else "",
                support_flag=flags.get("support", False),
                cert_expiring=flags.get("cert_expiring", False),
                task_failed=flags.get("task", False),
                failed_tasks=", ".join(t.path for t in found.failed_tasks) if found else "",
                unexpected_restarts=len(found.restarts) if found else 0,
                defender_problem=flags.get("defender", False),
                defender_issues=", ".join(found.defender_problems) if found else "",
                attention=any(flags.values()),
                issues=", ".join(ISSUE_TITLES[key] for key, on in flags.items() if on),
            )
        )
    return items


class StateResultModel(BaseModel):
    id: int = Field(description="Nummer des Systems")
    name: str = Field(description="Name, unter dem der kurze Lauf gespeichert wurde")


_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"description": "Token fehlt oder ist falsch"},
    404: {"description": "API aus (kein Token konfiguriert)"},
    429: {"description": "Zu viele Fehlversuche von dieser Adresse"},
}


@dataclass(frozen=True)
class CollectorHook:
    """Was mit dem Feld ``collector`` einer Meldung geschieht (seit 3.10.0).

    Die Regeln dazu gehören dem Monitoring; die Oberfläche (``web/api_mounts.py``) reicht sie
    herein, damit diese Anwendung das Monitoring nicht importiert.
    """

    clean: Callable[[object], str]
    """Prüft den Namen des Zulieferers; ``ValueError`` nennt das Feld und geht als 422 zurück."""
    assign: Callable[[int, str], object]
    """Merkt den Zulieferer am System (Nummer, Name), wenn noch keiner feststeht."""


def create_write_router(
    repository: SystemRepository,
    history_days: int = 365,
    dns_suffixes: tuple[str, ...] = (),
    *,
    collectors: CollectorHook | None = None,
) -> APIRouter:
    """``collectors``: ohne Angabe bleibt das Feld ``collector`` einer Meldung unbeachtet."""
    router = APIRouter()

    @router.post(
        "/report",
        response_model=ReportResultModel,
        summary="Meldung eines Systems: Betriebssystem, Adressen, installierte Software",
        description=(
            "JSON nach docs/systeme.md. Das System wird über name gefunden und beim ersten Mal "
            "angelegt; die Meldung ersetzt seinen Bestand, Unterschiede stehen danach im "
            "Verlauf. Höchstens 1 MB und 5000 Anwendungen. Braucht ein Token mit Schreibrecht."
        ),
        responses={
            **_RESPONSES,
            403: {"description": "Dieses Token darf nur lesen"},
            413: {"description": "Meldung zu groß"},
            422: {"description": "Meldung ungültig; detail nennt das Feld"},
        },
    )
    async def report(request: Request) -> ReportResultModel:
        payload = await read_json_body(request, MAX_REPORT_BYTES, too_large="Meldung zu groß")

        def decode() -> tuple[Report, str]:
            parsed = parse_report(payload)
            # Seit 3.10.0: Das Sammelskript nennt sich selbst (Feld collector, freiwillig).
            if (
                collectors is not None
                and isinstance(payload, dict)
                and payload.get("collector") is not None
            ):
                try:
                    return parsed, collectors.clean(payload.get("collector"))
                except ValueError as exc:
                    raise ReportError(str(exc)) from exc
            return parsed, ""

        try:
            # Prüfen im Threadpool, nicht im Event-Loop.
            parsed, collector = await run_in_threadpool(decode)
        except ReportError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        # Seit 1.33.0 ist der Name ein FQDN: Ein Kurzname wird aus fqdn oder über das DNS ergänzt.
        try:
            name = await run_in_threadpool(
                hostnames.complete, parsed.name, dns_suffixes, hint=parsed.fqdn
            )
        except hostnames.HostnameError as exc:
            raise HTTPException(status_code=422, detail=f"name: {exc}") from exc
        parsed = replace(parsed, name=name)
        try:
            result = await run_in_threadpool(
                repository.store_report, parsed, history_days=history_days
            )
        except OverflowError as exc:
            # Ein Zeitpunkt am Rand des Kalenders (Jahr 1 mit Zeitzone) lässt sich nicht nach
            # UTC umrechnen. Bis 2.6.3 war das ein 500.
            raise HTTPException(
                status_code=422, detail="Zeitpunkt außerhalb des Kalenders"
            ) from exc
        if collectors is not None and collector:
            # Die erste Meldung legt fest, welcher Zulieferer den Server prüft.
            await run_in_threadpool(collectors.assign, result.system_id, collector)
        logger.info(
            "Systemmeldung %s: %s, %d Anwendungen, %d Änderungen",
            parsed.name,
            "neu" if result.created else "aktualisiert",
            len(parsed.software),
            result.changes,
        )
        return ReportResultModel(
            id=result.system_id,
            name=parsed.name,
            created=result.created,
            changes=result.changes,
            software=len(parsed.software),
        )

    @router.post(
        "/state",
        response_model=StateResultModel,
        summary="Kurzer Lauf eines Systems: Neustart, Laufwerke, Dienste, geplante Aufgaben",
        description=(
            "Seit 3.2.0. Dasselbe JSON wie bei /report, aus einem Lauf des Sammelskripts mit "
            "-State (Windows) bzw. --state (Linux). Übernommen werden nur Neustart, Laufwerke, "
            "Dienste, geplante Aufgaben und unerwartete Neustarts; alles andere bleibt, wie die "
            "letzte volle Meldung es gesetzt hat. Das System muss bekannt sein. "
            "Braucht ein Token mit Schreibrecht."
        ),
        responses={
            **_RESPONSES,
            403: {"description": "Dieses Token darf nur lesen"},
            413: {"description": "Meldung zu groß"},
            422: {"description": "Meldung ungültig oder System unbekannt; detail nennt den Grund"},
        },
    )
    async def state(request: Request) -> StateResultModel:
        payload = await read_json_body(request, MAX_REPORT_BYTES, too_large="Meldung zu groß")
        try:
            parsed = await run_in_threadpool(parse_state, payload)
        except ReportError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            name = await run_in_threadpool(
                hostnames.complete, parsed.name, dns_suffixes, hint=parsed.fqdn
            )
        except hostnames.HostnameError as exc:
            raise HTTPException(status_code=422, detail=f"name: {exc}") from exc
        parsed = replace(parsed, name=name)
        try:
            system_id = await run_in_threadpool(repository.store_state, parsed)
        except OverflowError as exc:
            raise HTTPException(
                status_code=422, detail="Zeitpunkt außerhalb des Kalenders"
            ) from exc
        if system_id is None:
            raise HTTPException(
                status_code=422,
                detail="name: System unbekannt; zuerst eine volle Meldung an /report senden",
            )
        logger.info("Kurzer Lauf gemeldet: %s", parsed.name)
        return StateResultModel(id=system_id, name=parsed.name)

    return router


def create_read_router(
    repository: SystemRepository,
    view: Callable[[], ListView] | None = None,
    base_url: str | None = None,
) -> APIRouter:
    """``view`` liefert die Auswertung der Liste (Zustand, Prognose); ohne sie gibt es nur
    den Bestand."""
    router = APIRouter()

    @router.get(
        "",
        response_model=list[SystemItem],
        summary="Gemeldete Systeme lesen",
        description="Alle Systeme nach Name. Braucht ein Token mit Leserecht.",
        responses=_RESPONSES,
    )
    def list_systems() -> list[SystemItem]:
        tenants = repository.tenants()
        return [
            SystemItem(
                id=s.id,
                name=s.name,
                fqdn=s.fqdn,
                inventory=s.inventory,
                os_family=s.os_family,
                os_name=s.os_name,
                os_version=s.os_version,
                os_build=s.os_build,
                last_boot=s.last_boot,
                last_update=s.last_update,
                addresses=[a.label for a in s.addresses],
                networks=sorted({a.network for a in s.addresses if a.network}),
                software_count=s.software_count,
                os_revision=s.os_revision,
                os_display_version=s.os_display_version,
                reboot_pending=s.reboot_pending,
                cpu_name=s.hardware.cpu_name,
                cpu_cores=s.hardware.cpu_cores,
                cpu_logical=s.hardware.cpu_logical,
                memory_bytes=s.hardware.memory_bytes,
                disks=[
                    DiskItem(
                        name=d.name,
                        size_bytes=d.size_bytes,
                        free_bytes=d.free_bytes,
                        used_percent=d.used_percent,
                    )
                    for d in s.disks
                ],
                folders=[
                    FolderItem(
                        path=f.path,
                        exists=f.exists,
                        size_bytes=f.size_bytes,
                        file_count=f.file_count,
                        complete=f.complete,
                        reason=f.reason,
                    )
                    for f in s.folders
                ],
                first_report_at=s.first_report_at,
                last_report_at=s.last_report_at,
                tenants=list(tenants.get(s.id, ())),
            )
            for s in repository.list_systems()
        ]

    if view is None:
        return router

    @router.get(
        "/health",
        response_model=list[HealthItem],
        summary="Zustand je Server: Patch-Stand, Neustart, Laufwerke, Abfrage",
        description=(
            "Eine Zeile je Server mit denselben Kennzeichen wie die Liste im Portal, für "
            "Dashboards. attention ist true, wenn eines gesetzt ist; issues nennt sie in Worten. "
            "Braucht ein Token mit Leserecht (seit 2.14.0)."
        ),
        responses=_RESPONSES,
    )
    def list_health(
        attention: bool = Query(False, description="Nur Server mit mindestens einem Kennzeichen"),
    ) -> list[HealthItem]:
        items = health_items(view(), utc_now(), base_url)
        return [item for item in items if item.attention] if attention else items

    @router.get(
        "/disks",
        response_model=list[DiskRow],
        summary="Laufwerke aller Server mit Belegung und Prognose",
        description=(
            "Eine Zeile je Laufwerk, das vollste zuerst. forecast_days ist die Zahl der Tage, "
            "bis das Laufwerk bei gleichem Wachstum voll ist; ohne Prognose null, forecast_note "
            "nennt den Grund. Braucht ein Token mit Leserecht (seit 2.14.0)."
        ),
        responses=_RESPONSES,
    )
    def list_disks() -> list[DiskRow]:
        current = view()
        rows = []
        for system in current.systems:
            health = current.health.get(system.id)
            for disk in system.disks:
                forecast = health.forecasts.get(disk.name) if health else None
                rows.append(
                    DiskRow(
                        system_id=system.id,
                        system=system.name,
                        disk=disk.name,
                        size_bytes=disk.size_bytes,
                        free_bytes=disk.free_bytes,
                        used_bytes=disk.size_bytes - disk.free_bytes,
                        used_percent=disk.used_percent,
                        forecast_days=forecast.days if forecast else None,
                        growth_bytes_per_day=round(forecast.growth_per_day) if forecast else 0,
                        forecast_uncertain=forecast.uncertain if forecast else False,
                        forecast_note=forecast.reason_title if forecast else "",
                    )
                )
        return sorted(rows, key=lambda row: (-row.used_percent, row.system, row.disk))

    @router.get(
        "/disks/history",
        response_model=list[DiskSampleRow],
        summary="Verlauf der Belegung der Laufwerke",
        description=(
            "Messungen der letzten Tage oder zwischen from und to, älteste zuerst, für eine "
            "Verlaufskurve. Mit system nur "
            f"ein Server (Name wie im Portal). Höchstens {MAX_HISTORY_ROWS} Zeilen, bei mehr "
            "die neuesten. Braucht ein Token mit Leserecht (seit 2.14.0)."
        ),
        responses=_RESPONSES,
    )
    def disk_history(
        days: int = Query(30, ge=1, le=3650, description="So viele Tage zurück"),
        system: str = Query(
            "", max_length=255, description="Nur dieser Server; leer oder * = alle"
        ),
        start: int | None = Query(
            None,
            alias="from",
            ge=0,
            le=MAX_EPOCH_MS,
            description="Beginn in Millisekunden seit 1970 (Grafana: ${__from}); ersetzt days",
        ),
        end: int | None = Query(
            None,
            alias="to",
            ge=0,
            le=MAX_EPOCH_MS,
            description="Ende in Millisekunden seit 1970 (Grafana: ${__to})",
        ),
    ) -> list[DiskSampleRow]:
        names = {s.id: s.name for s in repository.list_systems()}
        wanted = system.strip().casefold()
        wanted = "" if wanted == "*" else wanted
        rows = []
        now = utc_now()
        since = now - timedelta(days=days)
        if start is not None:
            since = datetime.fromtimestamp(start / 1000, tz=UTC)
        until = datetime.fromtimestamp(end / 1000, tz=UTC) if end is not None else now
        history = repository.disk_history(since)
        for system_id, disks in history.items():
            name = names.get(system_id)
            if name is None or (wanted and name.casefold() != wanted):
                continue
            for disk, samples in disks.items():
                for sample in samples:
                    if sample.at > until:
                        continue
                    percent = (
                        100 * sample.used_bytes / sample.size_bytes if sample.size_bytes else 0
                    )
                    rows.append(
                        DiskSampleRow(
                            at=sample.at,
                            system=name,
                            disk=disk,
                            series=f"{name} {disk}",
                            size_bytes=sample.size_bytes,
                            used_bytes=sample.used_bytes,
                            used_percent=round(percent, 1),
                        )
                    )
        rows.sort(key=lambda row: (row.at, row.series))
        return rows[-MAX_HISTORY_ROWS:]

    @router.get(
        "/folders",
        response_model=list[FolderRow],
        summary="Ordnergrößen aller Server",
        description=(
            "Eine Zeile je Ordner und Server, der größte zuerst. "
            "Braucht ein Token mit Leserecht (seit 2.14.0)."
        ),
        responses=_RESPONSES,
    )
    def list_folders() -> list[FolderRow]:
        rows = [
            FolderRow(
                system_id=system.id,
                system=system.name,
                path=folder.path,
                exists=folder.exists,
                size_bytes=folder.size_bytes,
                file_count=folder.file_count,
                complete=folder.complete,
                reason=folder.reason,
            )
            for system in repository.list_systems()
            for folder in system.folders
        ]
        return sorted(rows, key=lambda row: (-row.size_bytes, row.system, row.path))

    return router
