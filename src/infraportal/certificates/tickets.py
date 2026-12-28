"""Tickets für Zertifikate: je bald ablaufendem Zertifikat genau ein Ticket in Azure DevOps.

Geprüft werden noch gültige, nicht archivierte Zertifikate ohne Ticket, die in weniger als
``threshold_days`` Tagen ablaufen. Die Nummer des angelegten Tickets wird am Zertifikat
gespeichert; ein Zertifikat mit Ticket bekommt nie ein zweites. Die Nummer bleibt am
Zertifikat, auch wenn es später ersetzt wird; der Nachfolger bekommt sein eigenes Ticket,
sobald er selbst fällig ist.

Reservierung und Anlage sind getrennt: Schlägt die Anlage fehl, wird die Reservierung
freigegeben und der nächste Lauf versucht es erneut. Die Anbindung selbst (Adresse, Token,
Felder) ist zentral: ``infraportal.integrations.azuredevops``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..db import utc_now
from ..devopstickets import NO_LOG, TicketLog
from ..env import ConfigError
from ..integrations.azuredevops.client import AzureDevOpsError, WorkItemClient, WorkItemDraft
from ..integrations.azuredevops.config import AzureDevOpsConfig
from ..jobs import JOB_CERTIFICATE_TICKETS, run_periodic
from ..shared import keep
from .config import CertificatesSettings, TicketSettings
from .repository import CertificateRecord, Repository
from .ticket_template import load_template

logger = logging.getLogger(__name__)

STALE_CLAIM = timedelta(minutes=15)
"""Ab diesem Alter gilt eine Reservierung ohne Ticket als Rest eines abgebrochenen Laufs."""


def build_draft(
    certificate: CertificateRecord, settings: CertificatesSettings, now: datetime
) -> WorkItemDraft:
    """Titel und Beschreibung aus der Vorlage, dazu die Fälligkeit."""
    zone = settings.display_timezone
    expires = certificate.not_after.astimezone(zone)
    meta = certificate.metadata
    link = f"{settings.base_url}/certificates/{certificate.id}" if settings.base_url else ""
    title, description = load_template(settings.tickets.template_text).render(
        {
            "ablaufdatum": f"{expires:%Y-%m-%d}",
            "ablaufzeit": f"{expires:%d.%m.%Y %H:%M}",
            "resttage": str((certificate.not_after - now).days),
            "produkte": ", ".join(meta.product_list) or certificate.display_name,
            "name": certificate.display_name,
            "seriennummer": certificate.serial_number,
            "art": meta.kind,
            "aussteller": certificate.issuer_common_name or certificate.issuer,
            "zweck": meta.purpose,
            "systeme": ", ".join(meta.system_list),
            "ausgestellt_fuer": certificate.common_name or certificate.subject,
            "mandant": ", ".join(meta.tenant_list),
            "sachgebiet": meta.team,
            "verantwortlich": meta.owner,
            "link": link,
        }
    )
    due = (expires - timedelta(days=settings.tickets.due_days_before_expiry)).date()
    return settings.tickets.draft(title, description, max(due, now.astimezone(zone).date()))


@dataclass(frozen=True)
class TicketOutcome:
    certificate_id: int
    name: str
    not_after: datetime
    work_item_id: int | None = None
    url: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class TicketRun:
    dry_run: bool
    created: list[TicketOutcome] = field(default_factory=list)
    """Angelegte Tickets; im Probelauf die Zertifikate, für die eines entstünde."""
    failed: list[TicketOutcome] = field(default_factory=list)
    not_attempted: int = 0
    """Nach dem ersten Fehler nicht mehr versuchte Zertifikate (nächster Lauf)."""

    def as_dict(self) -> dict[str, object]:
        def item(outcome: TicketOutcome) -> dict[str, object]:
            return {
                "certificate_id": outcome.certificate_id,
                "name": outcome.name,
                "not_after": outcome.not_after.isoformat(),
                "work_item_id": outcome.work_item_id,
                "url": outcome.url,
                "error": outcome.error,
            }

        return {
            "dry_run": self.dry_run,
            "created": [item(outcome) for outcome in self.created],
            "failed": [item(outcome) for outcome in self.failed],
            "not_attempted": self.not_attempted,
        }


class TicketService:
    def __init__(
        self,
        repository: Repository,
        settings: CertificatesSettings,
        devops: AzureDevOpsConfig,
        client: WorkItemClient,
    ) -> None:
        self._repository = repository
        self._settings = settings
        self._devops = devops
        self._client = client
        # Je Datenbank (seit 2.10.0): Ein Lauf des alten Dienstes und einer des neuen legten
        # nach dem Speichern einer Einstellung sonst dasselbe Ticket zweimal an.
        self._lock = keep(repository._db.path, "certificates.tickets.lock", threading.Lock)

    @property
    def settings(self) -> TicketSettings:
        return self._settings.tickets

    @property
    def devops(self) -> AzureDevOpsConfig:
        return self._devops

    def find_due(self, now: datetime | None = None) -> list[CertificateRecord]:
        now = now or utc_now()
        return self._repository.certificates_without_ticket_expiring_before(
            now, now + timedelta(days=self.settings.threshold_days), self.settings.skip_statuses
        )

    def validate(self, now: datetime | None = None) -> str:
        """Lässt den Server ein Ticket prüfen, ohne es zu speichern (Zugang, Felder, Regeln).

        Liefert den Namen des Zertifikats, mit dem geprüft wurde.
        """
        now = now or utc_now()
        due = self.find_due(now)
        if not due:
            raise AzureDevOpsError(
                "Kein fälliges Zertifikat ohne Ticket vorhanden, nichts zu prüfen"
            )
        self._client.validate(build_draft(due[0], self._settings, now))
        return due[0].display_name

    def run_once(
        self,
        now: datetime | None = None,
        *,
        dry_run: bool = False,
        client: WorkItemClient | None = None,
        log: TicketLog = NO_LOG,
    ) -> TicketRun:
        """Legt für jedes fällige Zertifikat ein Ticket an; bricht nach dem ersten Fehler ab.
        ``client``: der Zugang der Person, die den Lauf startet (seit 4.2.0); sonst das technische
        Konto. ``log``: je Ticket ein Eintrag im Änderungsprotokoll, mit Nummer oder Grund."""
        now = now or utc_now()
        if dry_run:
            return TicketRun(
                dry_run=True,
                created=[
                    TicketOutcome(cert.id, cert.display_name, cert.not_after)
                    for cert in self.find_due(now)
                ],
            )
        with self._lock:
            return self._run(now, client or self._client, log)

    def _run(self, now: datetime, client: WorkItemClient, log: TicketLog) -> TicketRun:
        due = self.find_due(now)
        created: list[TicketOutcome] = []
        failed: list[TicketOutcome] = []
        handled = 0
        for cert in due:
            handled += 1
            if not self._repository.claim_ticket(cert.id, utc_now() - STALE_CLAIM):
                continue  # ein anderer Lauf legt dieses Ticket gerade an
            subject = f"für Zertifikat {cert.id}: {cert.display_name}"
            try:
                work_item_id = client.create(build_draft(cert, self._settings, now))
            except Exception as exc:
                self._repository.release_ticket(cert.id)
                known = isinstance(exc, AzureDevOpsError | ConfigError)
                error = str(exc) if known else type(exc).__name__
                failed.append(
                    TicketOutcome(cert.id, cert.display_name, cert.not_after, error=error)
                )
                logger.error("Ticket für Zertifikat %s nicht angelegt: %s", cert.id, error)
                log.failed(subject, error)
                break
            self._repository.complete_ticket(cert.id, work_item_id)
            log.created(work_item_id, subject)
            created.append(
                TicketOutcome(
                    cert.id,
                    cert.display_name,
                    cert.not_after,
                    work_item_id=work_item_id,
                    url=self._devops.work_item_url(self.settings.project or "", work_item_id),
                )
            )
            logger.info("Ticket %s für Zertifikat %s angelegt", work_item_id, cert.id)
        self._repository.record_job(
            JOB_CERTIFICATE_TICKETS,
            ok=not failed,
            summary=f"{len(created)} angelegt, {len(failed)} fehlgeschlagen",
        )
        return TicketRun(
            dry_run=False, created=created, failed=failed, not_attempted=len(due) - handled
        )


def build_service(
    repository: Repository,
    settings: CertificatesSettings,
    devops: AzureDevOpsConfig | None,
    client: WorkItemClient | None,
) -> TicketService | None:
    """Der Ticket-Dienst, sofern Azure DevOps und das Projekt konfiguriert sind."""
    if devops is None or client is None or settings.tickets.project is None:
        return None
    return TicketService(repository, settings, devops, client)


def format_outcomes(outcomes: Sequence[TicketOutcome]) -> list[str]:
    """Zeilen für die Kommandozeile."""
    lines = []
    for outcome in outcomes:
        if outcome.error:
            state = f"FEHLER {outcome.error}"
        elif outcome.work_item_id:
            state = f"Ticket {outcome.work_item_id}"
        else:
            state = "Ticket würde angelegt"
        lines.append(f"{outcome.name} (Nr. {outcome.certificate_id}): {state}")
    return lines


async def run_ticket_scheduler(service: TicketService, interval_minutes: int) -> None:
    """Prüft periodisch; Fehler beenden die Schleife nie."""
    await run_periodic(
        JOB_CERTIFICATE_TICKETS, service.run_once, interval=interval_minutes * 60, log=logger
    )
