"""Schwachstellen: Endpunkte der zentralen API (/api/v1/vulnerabilities/…), nur lesend."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from ..db import utc_now
from .config import SEVERITY_KEYS, VulnerabilitySettings
from .repository import STATE_FIXED, STATE_OPEN, VulnerabilityRepository

_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"description": "Token fehlt oder ist falsch"},
    404: {"description": "API aus (kein Token konfiguriert)"},
    429: {"description": "Zu viele Fehlversuche von dieser Adresse"},
}
_SEVERITY_NAMES = {value: key for key, value in SEVERITY_KEYS.items()}
MAX_ITEMS = 5000


class FindingItem(BaseModel):
    plugin_id: int = Field(description="Nummer des Plugins im Security Center")
    plugin: str = Field(description="Name der Schwachstelle")
    host: str = Field(description="Name des Rechners im Security Center")
    system_id: int | None = Field(description="Nummer in Server / Systeme, null ohne Zuordnung")
    severity: str = Field(description="low, medium, high oder critical")
    state: str = Field(description="open oder fixed")
    remediation: str = Field(description="automatic (Patchlauf) oder manual")
    exploit: bool = Field(description="Ein Exploit ist bekannt")
    external: bool = Field(description="Der Server ist als extern erreichbar gekennzeichnet")
    cve: str = Field(description="CVE-Nummern, durch Komma getrennt")
    cvss: float | None = Field(description="CVSS-Wert")
    vpr: float | None = Field(description="VPR-Wert von Tenable")
    port: int = Field(description="Port, 0 ohne Port")
    protocol: str = Field(description="Protokoll des Ports")
    first_seen: datetime | None = Field(description="Erste Sichtung (UTC)")
    last_seen: datetime | None = Field(description="Letzte Sichtung (UTC)")
    due: datetime | None = Field(description="Frist der Behebung (UTC)")
    overdue: bool = Field(description="Offen und die Frist ist vorbei")
    fixed_at: datetime | None = Field(description="Behoben am (UTC), nur bei state=fixed")


class HostItem(BaseModel):
    id: int = Field(description="Nummer des Rechners in der Anwendung Schwachstellen")
    name: str = Field(description="Name des Rechners im Security Center")
    ip: str = Field(description="Adresse")
    os: str = Field(description="Betriebssystem laut Scan")
    system_id: int | None = Field(description="Nummer in Server / Systeme, null ohne Zuordnung")
    match: str = Field(description="Art der Zuordnung: fqdn, short, ip, ambiguous oder none")
    open: int = Field(description="Offene Funde")
    critical: int = Field(description="davon kritisch")
    high: int = Field(description="davon hoch")
    medium: int = Field(description="davon mittel")
    low: int = Field(description="davon niedrig")


def create_read_router(
    repository: VulnerabilityRepository, settings: VulnerabilitySettings
) -> APIRouter:
    router = APIRouter()

    @router.get(
        "/findings",
        response_model=list[FindingItem],
        summary="Funde lesen",
        description=(
            "Jeder Fund einzeln: eine Schwachstelle auf einem Rechner (und Port). Ohne Angabe"
            " die offenen Funde. Braucht ein Token mit Leserecht."
        ),
        responses=_RESPONSES,
    )
    def list_findings(
        state: Annotated[Literal["open", "fixed"], Query(description="open oder fixed")] = "open",
        remediation: Annotated[
            Literal["", "automatic", "manual"], Query(description="automatic oder manual")
        ] = "",
        severity: Annotated[
            Literal["", "low", "medium", "high", "critical"], Query(description="Schweregrad")
        ] = "",
        q: Annotated[
            str, Query(max_length=200, description="Text in Server, Name, CVE oder Ausgabe")
        ] = "",
        limit: Annotated[int, Query(ge=1, le=MAX_ITEMS, description="Höchstzahl")] = 1000,
    ) -> list[FindingItem]:
        now = utc_now()
        found = repository.findings(
            settings,
            state=STATE_FIXED if state == "fixed" else STATE_OPEN,
            automatic=None if not remediation else remediation == "automatic",
            severity=SEVERITY_KEYS[severity] if severity else None,
            text=q.strip(),
            limit=limit,
        )
        return [
            FindingItem(
                plugin_id=item.plugin_id,
                plugin=item.plugin_name,
                host=item.host,
                system_id=item.system_id,
                severity=_SEVERITY_NAMES.get(item.severity, str(item.severity)),
                state=item.state,
                remediation="automatic" if item.automatic else "manual",
                exploit=item.exploit,
                external=item.external,
                cve=item.cve,
                cvss=item.cvss,
                vpr=item.vpr,
                port=item.port,
                protocol=item.protocol,
                first_seen=item.first_seen,
                last_seen=item.last_seen,
                due=item.due,
                overdue=item.overdue(now),
                fixed_at=item.fixed_at,
            )
            for item in found
        ]

    @router.get(
        "/hosts",
        response_model=list[HostItem],
        summary="Rechner mit Funden lesen",
        description=(
            "Rechner aus dem Security Center mit der Zahl offener Funde je Schweregrad und der"
            " Zuordnung zu Server / Systeme. Braucht ein Token mit Leserecht."
        ),
        responses=_RESPONSES,
    )
    def list_hosts() -> list[HostItem]:
        return [
            HostItem(
                id=item.id,
                name=item.name,
                ip=item.ip,
                os=item.os,
                system_id=item.system_id,
                match=item.match,
                open=item.total,
                critical=item.counts.get(4, 0),
                high=item.counts.get(3, 0),
                medium=item.counts.get(2, 0),
                low=item.counts.get(1, 0),
            )
            for item in repository.hosts()
        ]

    return router
