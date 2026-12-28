"""Tickets für Firewall-Regeln: die neuen Ports eines Bearbeitungsvorgangs in einem Ticket.

Der Inhalt eines Tickets wird beim Speichern festgehalten. Scheitert die Anlage in Azure DevOps,
bleiben die Regeln gespeichert, und das Ticket lässt sich mit demselben Inhalt erneut anlegen.
Die Anbindung selbst (Adresse, Token, Felder) ist zentral: ``infraportal.integrations.azuredevops``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, tzinfo
from typing import cast

from ..db import utc_now
from ..devopstickets import NO_LOG, TicketLog, send
from ..integrations.azuredevops.client import WorkItemClient, WorkItemDraft
from ..integrations.azuredevops.config import AzureDevOpsConfig
from ..integrations.azuredevops.target import due_in
from ..shared import keep
from .config import FirewallTicketSettings, load_firewall_template
from .models import PendingTicket, RuleRecord, SavedRule, ServerRecord
from .repository import Repository
from .validation import format_port_list

logger = logging.getLogger(__name__)

DUE_DAYS = 30
"""Frist ab Anlage; eine Regel hat kein Ablaufdatum."""
_NONE = "—"


class RuleNotFoundError(LookupError):
    """Server oder Regel gibt es nicht."""


class RuleHasTicketError(ValueError):
    """Die Regel hat schon ein Ticket; es entsteht kein zweites."""

    def __init__(self, number: str) -> None:
        super().__init__(f"Die Regel hat bereits das Ticket {number}")
        self.number = number


@dataclass(frozen=True)
class RuleTicket:
    work_item_id: int
    url: str


@dataclass(frozen=True)
class TicketRow:
    """Eine Regel im Ticket; nur Text, damit der Inhalt unverändert gespeichert werden kann."""

    art: str
    quelle: str
    ziel: str
    protokoll: str
    neue_ports: str
    bisherige_ports: str
    mandant: str
    zweck: str
    formular: str


def new_port_ranges(
    old: Sequence[tuple[int, int]], new: Sequence[tuple[int, int]]
) -> list[tuple[int, int]]:
    """Teile der neuen Ports, die die alten nicht abdecken; aufsteigend."""
    remaining = list(new)
    for old_from, old_to in old:
        parts: list[tuple[int, int]] = []
        for new_from, new_to in remaining:
            if new_to < old_from or new_from > old_to:
                parts.append((new_from, new_to))
                continue
            if new_from < old_from:
                parts.append((new_from, old_from - 1))
            if new_to > old_to:
                parts.append((old_to + 1, new_to))
        remaining = parts
    return remaining


def _row(rule: RuleRecord, server_ip: str, art: str, ports: str, before: str) -> TicketRow:
    return TicketRow(
        art=art,
        quelle=rule.source(server_ip),
        ziel=rule.destination(server_ip),
        protokoll=rule.protocol.title,
        neue_ports=ports,
        bisherige_ports=before,
        mandant=", ".join(rule.tenant_list),
        zweck=rule.description,
        formular=rule.form_url,
    )


def ticket_row(saved: SavedRule, server_ip: str) -> TicketRow | None:
    """Was aus dieser Speicherung ins Ticket gehört; ``None``, wenn keine neuen Ports entstanden."""
    old, new = saved.before, saved.after
    # Eine selbst eingetragene Ticket-Nr. bedeutet: Es gibt schon ein Ticket für diese Änderung.
    if new.ticket_reference and (old is None or new.ticket_reference != old.ticket_reference):
        return None
    if old is None:
        return _row(new, server_ip, "neu", new.ports, _NONE)
    same_connection = (
        old.server_role is new.server_role
        and old.peer == new.peer
        and old.protocol is new.protocol
        and old.address_id == new.address_id
    )
    if not same_connection:
        return _row(new, server_ip, "neu", new.ports, _NONE)
    ranges = new_port_ranges(old.port_ranges, new.port_ranges)
    if not ranges:
        return None
    return _row(new, server_ip, "erweitert", format_port_list(ranges), old.ports)


def ticket_payload(
    server: ServerRecord,
    rows: list[TicketRow],
    link: str,
    server_ips: list[str] | None = None,
) -> dict[str, object]:
    """server_ips: Adressen der Regeln im Ticket (seit 1.27.0, ein Server kann mehrere haben)."""
    used = list(dict.fromkeys(ip for ip in server_ips or () if ip)) or [server.own_label]
    return {
        "server": server.name,
        "server_ip": ", ".join(used),
        "link": link,
        "rows": [asdict(row) for row in rows],
    }


def build_draft(
    payload: dict[str, object],
    settings: FirewallTicketSettings,
    now: datetime,
    zone: tzinfo,
) -> WorkItemDraft:
    """``zone``: Zeitzone des Portals; in ihr zählt die Frist ab heute (bis 4.11.0 in UTC)."""
    template = load_firewall_template(settings.template_text)
    rows = cast("list[dict[str, str]]", payload["rows"])
    title, description = template.render(
        {
            "server": str(payload["server"]),
            "server_ip": str(payload["server_ip"]),
            "anzahl": str(len(rows)),
            "link": str(payload["link"]),
        },
        rows,
    )
    return settings.draft(title, description, due_in(DUE_DAYS, now, zone))


class RuleTicketService:
    def __init__(
        self,
        repository: Repository,
        settings: FirewallTicketSettings,
        devops: AzureDevOpsConfig,
        client: WorkItemClient,
        base_url: str | None = None,
        *,
        zone: tzinfo,
    ) -> None:
        """``zone``: Zeitzone des Portals, für die Fälligkeit."""
        self._settings = settings
        self._zone = zone
        self._repository = repository
        self._devops = devops
        self._client = client
        self._base_url = base_url
        # Je Datenbank (seit 2.10.0), siehe certificates/tickets.py.
        self._lock = keep(repository._db.path, "firewall.tickets.lock", threading.RLock)

    def link(self, server_id: int) -> str:
        return f"{self._base_url}/servers/{server_id}" if self._base_url else ""

    def submit(
        self,
        pending: PendingTicket,
        client: WorkItemClient | None = None,
        log: TicketLog = NO_LOG,
    ) -> RuleTicket:
        """Legt ein gespeichertes Ticket in Azure DevOps an und trägt die Nummer ein. ``client``:
        der Zugang der Person, die es auslöst (seit 4.2.0); sonst das technische Konto. ``log``:
        Eintrag im Änderungsprotokoll mit Nummer oder Grund. Scheitert die Anlage, auch an einer
        ungültigen Vorlage, ist das ``TicketNotCreated`` (ein ``AzureDevOpsError``)."""
        with self._lock:
            current = self._repository.get_pending_ticket(pending.server_id, pending.id)
            if current is None:
                raise RuleNotFoundError
            payload = current.payload
            rows = payload.get("rows")
            subject = f"{payload.get('server', '')}: {len(rows) if isinstance(rows, list) else 0}"
            subject += " Regel(n)"

            def create() -> int:
                draft = build_draft(payload, self._settings, utc_now(), self._zone)
                return (client or self._client).create(draft)

            number = send(log, subject, create)
            self._repository.complete_rule_ticket(current.id, number)
            logger.info("Ticket %s für Server %s angelegt", number, current.server_id)
            return RuleTicket(
                number, self._devops.work_item_url(self._settings.project or "", number)
            )

    def create_for_rule(
        self, server_id: int, rule_id: int, created_by_id: int | None
    ) -> RuleTicket:
        """Ein Ticket mit allen Ports einer Regel, die noch keines hat (API).

        Ein Ticket der Regel, das noch nicht in Azure DevOps steht (früherer Fehlversuch),
        wird erneut gesendet statt ein weiteres anzulegen. Prüfung und Anlage laufen unter
        der Sperre: Bis 2.6.3 hinterließ jeder gescheiterte Aufruf ein eigenes offenes
        Ticket, und „Ticket erneut anlegen“ machte daraus mehrere Tickets zur selben Regel.
        """
        with self._lock:
            server = self._repository.get_server(server_id)
            rule = self._repository.get_rule(server_id, rule_id)
            if server is None or rule is None:
                raise RuleNotFoundError
            existing = rule.ticket_numbers
            if existing:
                raise RuleHasTicketError(existing)
            pending = self._repository.pending_ticket_for_rule(server_id, rule_id)
            if pending is None:
                row = _row(rule, server.ip_address, "neu", rule.ports, _NONE)
                pending = self._repository.add_rule_ticket(
                    server_id,
                    ticket_payload(server, [row], self.link(server_id), [rule.server_ip]),
                    [rule_id],
                    created_by_id,
                )
            return self.submit(pending)
