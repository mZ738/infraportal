"""Zertifikatsinventar: Endpunkte der zentralen API (/api/v1/certmanager/…)."""

from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field

from ..apiformat import CODE_UPSTREAM_FAILED, problem
from ..db import utc_now
from ..integrations.azuredevops.config import AzureDevOpsConfig
from .config import CertificatesSettings
from .monitoring import MonitorService
from .notify import days_remaining
from .repository import CertificateRecord, Repository
from .tickets import TicketService
from .weakness import find_weaknesses


class TicketItem(BaseModel):
    certificate_id: int = Field(description="Nummer des Zertifikats im Inventar")
    name: str = Field(description="Angezeigter Name des Zertifikats")
    not_after: datetime = Field(description="Ablauf des Zertifikats (UTC)")
    work_item_id: int | None = Field(description="Nummer des angelegten Tickets")
    url: str | None = Field(description="Adresse des Tickets in Azure DevOps")
    error: str | None = Field(description="Fehlermeldung, falls die Anlage scheiterte")


class TicketRunResult(BaseModel):
    dry_run: bool = Field(description="Probelauf: Es wurde nichts angelegt")
    created: list[TicketItem] = Field(
        description="Angelegte Tickets; im Probelauf die Zertifikate, für die eines entstünde"
    )
    failed: list[TicketItem] = Field(description="Zertifikate, deren Ticket nicht entstand")
    not_attempted: int = Field(
        description="Nach dem ersten Fehler nicht mehr versuchte Zertifikate (nächster Lauf)"
    )


class CertificateItem(BaseModel):
    """Felder für Dashboards; bewusst ohne PEM, Notizen und Workflow."""

    id: int = Field(description="Nummer des Zertifikats im Inventar")
    name: str = Field(description="Angezeigter Name")
    common_name: str | None = Field(description="Common Name")
    not_after: datetime = Field(description="Ablauf (UTC)")
    not_after_month: str = Field(description="Monat des Ablaufs, z. B. 2026-12")
    days_remaining: int = Field(description="Tage bis zum Ablauf, negativ wenn abgelaufen")
    state_title: str = Field(description="Zustand in Worten")
    state: str = Field(
        description=(
            "Ampel: expired, critical (bis 7 Tage), warning (bis zur größten Warnschwelle,"
            " Vorgabe 30 Tage) oder ok"
        )
    )
    status: str = Field(description="Manueller Status")
    kind: str = Field(description="Art")
    team: str = Field(description="{TERM.one}")
    products: str = Field(description="Produkte, kommagetrennt")
    tenants: str = Field(description="Mandanten, kommagetrennt")
    systems: str = Field(description="Server / System, kommagetrennt")
    applications: str = Field(description="Anwendungen, kommagetrennt")
    owner: str = Field(description="Verantwortlich")
    issuer: str = Field(description="Aussteller")
    external_dependency: bool = Field(description="Externe Abhängigkeit")
    renewal: str = Field(default="", description="Erneuerung: ACME, ADCS, manuell oder leer")
    weaknesses: str = Field(
        default="",
        description=(
            "Schwächen, kommagetrennt, z. B. RSA 1024 Bit, SHA-1-Signatur; leer, wenn keine"
            " erkannt ist"
        ),
    )
    self_signed: bool = Field(
        default=False, description="Selbstsigniert; bei einer Root-CA immer false"
    )
    archived: bool = Field(description="Archiviert")
    ticket_id: int | None = Field(description="Nummer des Tickets")
    ticket_url: str | None = Field(description="Adresse des Tickets in Azure DevOps")
    url: str | None = Field(description="Direktlink ins Portal (braucht BASE_URL)")


class MonitorTargetItem(BaseModel):
    """Ein Ziel der Überwachung und was dort zuletzt ausgeliefert wurde."""

    host: str = Field(description="Hostname oder IP-Adresse")
    port: int = Field(description="Port")
    origin: str = Field(description="auto (aus den DNS-Namen) oder manual (von Hand)")
    status: str = Field(
        description=(
            "ok, other (anderes Inventar-Zertifikat), unknown (nicht im Inventar), "
            "unreachable, blocked (Adresse nicht erlaubt), paused oder new"
        )
    )
    error: str = Field(description="Grund, falls nicht erreichbar oder nicht erlaubt")
    served_fingerprint_sha256: str = Field(
        description="Fingerabdruck des ausgelieferten Zertifikats"
    )
    served_certificate_id: int | None = Field(description="Nummer im Inventar, falls bekannt")
    team: str = Field(
        default="",
        description="{TERM.one}, abgeleitet vom zugeordneten, ausgelieferten oder"
        " erwarteten Zertifikat; leer, wenn keins eins hat",
    )
    served_not_after: datetime | None = Field(description="Ablauf des ausgelieferten Zertifikats")
    expected_certificate_ids: list[int] = Field(
        description="Zertifikate im Inventar, deren DNS-Namen auf den Host passen"
    )
    last_check_at: datetime | None = Field(description="Letzte Prüfung (UTC)")
    last_success_at: datetime | None = Field(description="Letzte erfolgreiche Prüfung (UTC)")
    paused_at: datetime | None = Field(description="Pausiert seit (UTC)")


STATE_TITLES = {
    "expired": "abgelaufen",
    "critical": "Ablauf in 7 Tagen",
    "warning": "Ablauf in {days} Tagen",
    "ok": "in Ordnung",
}
"""``state_title`` je Stufe. ``{days}`` ist die größte Warnschwelle (``NOTIFY_THRESHOLDS_DAYS``,
Vorgabe 30), nach der auch die Oberfläche „Warnung“ zeigt; bis 4.11.0 rechnete die API fest
mit 30 Tagen."""


class CertificateReader:
    """Lesender Zugriff für die API."""

    def __init__(
        self,
        repository: Repository,
        settings: CertificatesSettings,
        devops: AzureDevOpsConfig | None,
        monitor: MonitorService | None = None,
    ) -> None:
        self._repository = repository
        self._settings = settings
        self._devops = devops
        self._monitor = monitor

    def monitor_targets(self) -> list[MonitorTargetItem] | None:
        if self._monitor is None or not self._settings.monitoring.enabled:
            return None
        return [
            MonitorTargetItem(
                host=v.target.host,
                port=v.target.port,
                origin=v.target.origin,
                status=v.status,
                error=v.target.error,
                served_fingerprint_sha256=v.target.served_fingerprint,
                served_certificate_id=v.served_id,
                team=v.team,
                served_not_after=v.target.served_not_after,
                expected_certificate_ids=[c.id for c in v.expected],
                last_check_at=v.target.last_check_at,
                last_success_at=v.target.last_success_at,
                paused_at=v.target.paused_at,
            )
            for v in self._monitor.views()
        ]

    def _item(self, cert: CertificateRecord, now: datetime) -> CertificateItem:
        days = days_remaining(cert, now)
        warn_days = max(self._settings.notify_thresholds_days)
        if cert.not_after <= now:
            state = "expired"
        elif cert.not_after - now <= timedelta(days=7):
            state = "critical"
        elif cert.not_after - now <= timedelta(days=warn_days):
            state = "warning"
        else:
            state = "ok"
        meta = cert.metadata
        findings = find_weaknesses(cert)
        project = self._settings.tickets.project
        return CertificateItem(
            id=cert.id,
            name=cert.display_name,
            common_name=cert.common_name,
            not_after=cert.not_after,
            not_after_month=cert.not_after.strftime("%Y-%m"),
            days_remaining=days,
            state=state,
            state_title=STATE_TITLES[state].format(days=warn_days),
            status=meta.status,
            kind=meta.kind,
            team=meta.team,
            products=meta.products,
            tenants=meta.tenants,
            systems=meta.system,
            applications=meta.applications,
            owner=meta.owner,
            issuer=cert.issuer_common_name or cert.issuer,
            external_dependency=meta.external_dependency,
            renewal=meta.renewal,
            weaknesses=", ".join(w.label for w in findings.weaknesses),
            self_signed=findings.self_signed,
            archived=cert.archived,
            ticket_id=cert.ticket_id,
            ticket_url=(
                self._devops.work_item_url(project, cert.ticket_id)
                if self._devops and project and cert.ticket_id
                else None
            ),
            url=(
                f"{self._settings.base_url}/certificates/{cert.id}"
                if self._settings.base_url
                else None
            ),
        )

    def list(
        self, expiring_within_days: int | None, include_inactive: bool
    ) -> list[CertificateItem]:
        now = utc_now()
        certificates = self._repository.list_certificates(include_archived=include_inactive)
        if not include_inactive:
            skip = {status.casefold() for status in self._settings.tickets.skip_statuses}
            certificates = [c for c in certificates if c.metadata.status.casefold() not in skip]
        if expiring_within_days is not None:
            limit = now + timedelta(days=expiring_within_days)
            certificates = [c for c in certificates if c.not_after < limit]
        return [self._item(cert, now) for cert in certificates]


def create_read_router(reader: CertificateReader) -> APIRouter:
    router = APIRouter()

    @router.get(
        "/certificates",
        response_model=list[CertificateItem],
        summary="Zertifikate lesen, z. B. für ein Grafana-Dashboard",
        description=(
            "Liste nach Ablauf sortiert, die kürzeste Restlaufzeit zuerst. Abgelaufene sind dabei. "
            "Ohne include_inactive fehlen archivierte Zertifikate und solche mit einem "
            "ausgenommenen Status (CERT_TICKETS_SKIP_STATUSES). Ohne PEM, Notizen und Workflow. "
            "Braucht ein Token mit Leserecht."
        ),
        responses={
            401: {"description": "Token fehlt oder ist falsch"},
            404: {"description": "API aus (kein Token konfiguriert)"},
            429: {"description": "Zu viele Fehlversuche von dieser Adresse"},
        },
    )
    def list_certificates(
        expiring_within_days: int | None = Query(
            None, ge=0, le=36500, description="Nur Zertifikate, die in weniger Tagen ablaufen"
        ),
        include_inactive: bool = Query(
            False, description="Auch archivierte und mit ausgenommenem Status"
        ),
    ) -> list[CertificateItem]:
        return reader.list(expiring_within_days, include_inactive)

    @router.get(
        "/monitoring",
        response_model=list[MonitorTargetItem],
        summary="Überwachung: welches Zertifikat liefern die Adressen aus",
        description=(
            "Alle Ziele der Überwachung mit dem zuletzt ausgelieferten Zertifikat und dem "
            "Abgleich mit dem Inventar. Braucht ein Token mit Leserecht."
        ),
        responses={
            401: {"description": "Token fehlt oder ist falsch"},
            404: {"description": "API aus oder Überwachung ausgeschaltet (MONITOR_ENABLED)"},
            429: {"description": "Zu viele Fehlversuche von dieser Adresse"},
        },
    )
    def list_monitor_targets() -> list[MonitorTargetItem]:
        targets = reader.monitor_targets()
        if targets is None:
            raise HTTPException(status_code=404, detail="Überwachung ist ausgeschaltet")
        return targets

    return router


def create_router(tickets: TicketService | None) -> APIRouter:
    router = APIRouter()

    @router.post(
        "/tickets/run",
        response_model=TicketRunResult,
        summary="Tickets für bald ablaufende Zertifikate anlegen",
        description=(
            "Legt in Azure DevOps je Zertifikat ein Ticket an, wenn es noch gültig und nicht "
            "archiviert ist, in weniger als der eingestellten Zahl von Tagen abläuft "
            "(CERT_TICKETS_THRESHOLD_DAYS, Vorgabe 45), keinen ausgenommenen Status trägt und "
            "noch kein Ticket hat. Die Nummer des Tickets wird am Zertifikat gespeichert. "
            "Ein zweiter Aufruf legt deshalb nichts doppelt an."
        ),
        responses={
            401: {"description": "Token fehlt oder ist falsch"},
            404: {
                "description": "API aus (kein Token angelegt) oder Azure DevOps nicht konfiguriert"
            },
            429: {"description": "Zu viele Fehlversuche von dieser Adresse"},
            502: {
                "description": (
                    "Azure DevOps hat ein Ticket abgelehnt oder ist nicht erreichbar: Fehlerformat"
                    " der API (code upstream_failed), daneben die Felder des Ergebnisses"
                ),
            },
        },
    )
    def run_tickets(
        dry_run: bool = Query(
            False, description="Nur melden, für welche Zertifikate ein Ticket entstünde"
        ),
    ) -> TicketRunResult | Response:
        if tickets is None:
            raise HTTPException(
                status_code=404,
                detail="Tickets sind nicht konfiguriert (AZDO_URL, AZDO_PAT, CERT_TICKETS_PROJECT)",
            )
        run = tickets.run_once(dry_run=dry_run)
        result = TicketRunResult.model_validate(run.as_dict())
        if run.failed:
            # Seit 4.0.0 im Fehlerformat der API wie jeder Fehler; das
            # Ergebnis des Laufs steht als Erweiterungsfelder daneben. Bis 3.x nur das Ergebnis.
            return problem(
                502,
                f"Azure DevOps hat {len(run.failed)} Ticket(s) nicht angelegt",
                code=CODE_UPSTREAM_FAILED,
                extra=result.model_dump(mode="json"),
            )
        return result

    return router
