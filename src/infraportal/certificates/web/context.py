"""Gemeinsame Abhängigkeiten der Router (in create_app erzeugt)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from ...audit import AuditLog
from ...crosslinks import ServerRef
from ...followups import Followups
from ...hostnames import HostnameError, complete_list
from ...integrations.azuredevops.client import WorkItemClient
from ...suggestions import SuggestionStore
from ...ui.kit import Note, ReadForm, Render, no_note
from ..config import CertificatesSettings
from ..monitoring import MonitorService
from ..repository import CertificateMetadata, CertificateRecord, Repository
from ..server_csr import ServerCsr
from ..tickets import TicketService


@dataclass(frozen=True, slots=True)
class WebContext:
    """Einstellungen, Datenzugriff und Hilfsfunktionen, die alle Router teilen."""

    settings: CertificatesSettings
    repository: Repository
    suggestion_store: SuggestionStore
    templates: Jinja2Templates
    firewall_server: Callable[[str], dict[str, object] | None] | None
    firewall_servers: Callable[[], list[ServerRef]] | None
    """Alle Server des Firewall-Managements, für die Spalte Server der Überwachung."""
    system_fqdns: Callable[[], list[str]] | None
    """Vollständige Namen der gemeldeten Systeme, als Vorschlag für ein Überwachungsziel."""
    redirect: Callable[[str], RedirectResponse]
    read_form: ReadForm
    render: Render
    load_certificate: Callable[[int], CertificateRecord]
    note: Note = no_note
    """Fachlicher Eintrag im Änderungsprotokoll: (request, session, Aktion, Ziel)."""
    audit: AuditLog | None = None
    """Das Änderungsprotokoll selbst, für Einträge mit Ergebnis (Tickets, ``devopstickets``)."""
    tickets: TicketService | None = None
    ticket_client: Callable[[int], WorkItemClient | None] = lambda user_id: None
    """Zugang der Person zu Azure DevOps (Benutzer-ID), mit dem sie Tickets anlegt: nur ihr
    eigenes Token, sonst ``OwnTokenRequired``. None nur ohne Portal (der gemeinsame)."""
    has_pat: Callable[[int], bool] = lambda user_id: True
    """Ob die Person ein eigenes Zugriffstoken hinterlegt hat; ohne zeigt die Seite den Hinweis
    schon vor dem Absenden."""
    monitor: MonitorService | None = None
    dns_suffixes: tuple[str, ...] = ()
    """DNS-Suffixe des Portals, um einen Kurznamen unter „Server / System“ zu ergänzen."""
    known_system: Callable[[str], bool] | None = None
    """Gibt es diesen Server schon? Gesetzt, wenn eine Anwendung Server anlegen kann (2.5.0):
    Dann nimmt „Server / System“ nur vorhandene Server, angelegt wird in Server / Systeme."""
    servers_app_title: str = "Server / Systeme"
    """Anwendung, in der man Server anlegt."""
    followups: Followups | None = None
    """Verweise vor dem Löschen zeigen, danach Aufgaben anlegen (seit 3.65.0)."""
    server_csr: ServerCsr | None = None
    """CSR auf einem Windows-Server erzeugen und annehmen (seit 3.68.0)."""

    def with_fqdns(
        self, metadata: CertificateMetadata, stored: tuple[str, ...] = ()
    ) -> CertificateMetadata:
        """„Server / System“ als FQDN je Eintrag (seit 1.34.0); wirft HostnameError."""
        names = complete_list(metadata.system_list, self.dns_suffixes, stored=stored)
        if self.known_system is not None:
            kept = {name.casefold() for name in stored}
            unknown = [
                name
                for name in names
                if name.casefold() not in kept and not self.known_system(name)
            ]
            if unknown:
                listed = ", ".join(f"„{name}“" for name in unknown)
                raise HostnameError(
                    f"Server / System: {listed} gibt es noch nicht. Server anlegen darf, wer in"
                    f" {self.servers_app_title} die Rolle „Benutzer“ hat; danach hier eintragen."
                )
        return replace(metadata, system=", ".join(names))
