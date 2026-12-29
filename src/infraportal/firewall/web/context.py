"""Gemeinsame Abhängigkeiten der Router (in create_app erzeugt)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from ...audit import AuditLog
from ...config import Settings
from ...followups import Followups, Gone
from ...integrations.azuredevops.client import WorkItemClient
from ...suggestions import SuggestionStore
from ...ui.kit import Note, ReadForm, Render, no_note
from ..models import RuleRecord, ServerRecord
from ..repository import Repository
from ..tickets import RuleTicketService

if TYPE_CHECKING:
    from ...systems.web.context import MonitorView
    from ..portcheck import PortCheckService
    from ..reviews import ReviewStore


@dataclass(frozen=True, slots=True)
class WebContext:
    """Einstellungen, Datenzugriff und Hilfsfunktionen, die alle Router teilen."""

    settings: Settings
    repository: Repository
    suggestion_store: SuggestionStore
    templates: Jinja2Templates
    certificate_count: Callable[[str], int] | None
    redirect: Callable[[str], RedirectResponse]
    read_form: ReadForm
    render: Render
    load_server: Callable[[int], ServerRecord]
    load_rule: Callable[[int, int], RuleRecord]
    note: Note = no_note
    """Fachlicher Eintrag im Änderungsprotokoll: (request, session, Aktion, Ziel)."""
    audit: AuditLog | None = None
    """Das Änderungsprotokoll selbst, für Einträge mit Ergebnis (Tickets, ``devopstickets``)."""
    tickets: RuleTicketService | None = None
    ticket_client: Callable[[int], WorkItemClient | None] = lambda user_id: None
    """Zugang der Person zu Azure DevOps (Benutzer-ID), mit dem sie Tickets anlegt: nur ihr
    eigenes Token, sonst ``OwnTokenRequired``. None nur ohne Portal (der gemeinsame)."""
    has_pat: Callable[[int], bool] = lambda user_id: True
    """Ob die Person ein eigenes Zugriffstoken hinterlegt hat; ohne zeigt die Seite den Hinweis
    schon vor dem Absenden."""
    monitor_views: Callable[[], Sequence[MonitorView]] | None = None
    """Überwachungsziele des Zertifikatsinventars, wenn es läuft und überwacht."""
    system_addresses: Callable[[str], list[tuple[str, str]]] | None = None
    """(IP-Adresse, Netz) aus der Meldung des gleichnamigen Systems, wenn Systeme läuft."""
    settings_prefix: str = "/firewall"
    """Pfad der Anwendung; für Adressen in Formularen (seit 3.37.0)."""
    server_form: str = ""
    """Pfad der Anwendung mit dem Serverformular (/systems), wenn Server / Systeme läuft (2.5.0).
    Leer: Das Firewall-Management hängt das Formular selbst ein (web/serverform.py)."""
    followups: Followups | None = None
    """Verweise vor dem Löschen zeigen, danach Aufgaben anlegen (seit 3.65.0)."""
    port_check: PortCheckService | None = None
    """Portprüfung der Regeln (seit 3.68.0), wenn Server / Systeme läuft."""
    reviews: ReviewStore | None = None
    """Bestätigte Regeln (firewall/reviews.py)."""


def rule_gone(server: ServerRecord, rule: RuleRecord) -> Gone:
    """Eine Regel heißt wie in den Verweisen (``tasklinks``): Server ↔ Gegenstelle (Ports)."""
    ports = f" ({rule.protocol.title} {rule.ports})" if rule.ports else ""
    return Gone("firewall/rules", rule.id, f"{server.name} ↔ {rule.peer}{ports}", server.team)


def server_gone(server: ServerRecord, rules: list[RuleRecord]) -> list[Gone]:
    """Der Server zuerst, dann alle Regeln, die mit ihm verschwinden."""
    return [
        Gone("firewall/servers", server.id, server.name, server.team),
        *(rule_gone(server, rule) for rule in rules),
    ]
