"""Firewall-Management: Endpunkte der zentralen API (/api/v1/firewall/…)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..integrations.azuredevops.client import AzureDevOpsError
from .repository import Repository
from .tickets import RuleHasTicketError, RuleNotFoundError, RuleTicketService


class RuleTicketResult(BaseModel):
    work_item_id: int = Field(description="Nummer des angelegten Tickets")
    url: str = Field(description="Adresse des Tickets in Azure DevOps")


def create_router(tickets: RuleTicketService | None) -> APIRouter:
    router = APIRouter()

    @router.post(
        "/servers/{server_id}/rules/{rule_id}/ticket",
        response_model=RuleTicketResult,
        summary="Ticket für eine Firewall-Regel anlegen",
        description=(
            "Legt in Azure DevOps ein Ticket mit allen Ports dieser Regel an und trägt die Nummer "
            "im Verlauf der Regel ein. Eine Regel mit Ticket-Nr. oder Ticket bekommt kein zweites."
        ),
        responses={
            401: {"description": "Token fehlt oder ist falsch"},
            404: {"description": "Regel unbekannt, API aus oder Azure DevOps nicht konfiguriert"},
            409: {"description": "Die Regel hat bereits ein Ticket"},
            429: {"description": "Zu viele Fehlversuche von dieser Adresse"},
            502: {"description": "Azure DevOps hat das Ticket abgelehnt oder ist nicht erreichbar"},
        },
    )
    def create_ticket(server_id: int, rule_id: int) -> RuleTicketResult:
        if tickets is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    "Tickets sind nicht konfiguriert (AZDO_URL, AZDO_PAT, FIREWALL_TICKETS_PROJECT)"
                ),
            )
        try:
            ticket = tickets.create_for_rule(server_id, rule_id, None)
        except RuleNotFoundError:
            raise HTTPException(status_code=404, detail="Regel nicht gefunden") from None
        except RuleHasTicketError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except AzureDevOpsError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None
        return RuleTicketResult(work_item_id=ticket.work_item_id, url=ticket.url)

    return router


class ServerItem(BaseModel):
    id: int = Field(description="Nummer des Servers im Firewall-Management")
    name: str = Field(description="Name des Servers (FQDN) bzw. des Client-Netzes")
    addresses: list[str] = Field(
        description="IP-Adressen, die erste zuerst; beim Client-Netz sein Bereich oder leer"
    )
    network: str = Field(description="Netz der ersten Adresse in CIDR-Schreibweise")
    vlan: int | None = Field(description="VLAN der ersten Adresse; null = keines")
    team: str = Field(description="{TERM.one}")
    products: str = Field(description="Produkte")
    applications: str = Field(description="Anwendung, z. B. eine SAP-SID")
    rules: int = Field(description="Zahl der Firewall-Regeln")
    kind: str = Field(description="server oder client_net (seit 3.37.0)")
    net_type: str = Field(description="Client-Netz: Art des Netzes")
    owner: str = Field(description="Client-Netz: Verantwortlich")
    tenants: str = Field(description="Client-Netz: Mandanten des Netzes")


def create_read_router(repository: Repository) -> APIRouter:
    """Lesende Endpunkte (seit 1.44.0); bis dahin hatte das Firewall-Management nur den
    schreibenden für Tickets."""
    router = APIRouter()

    @router.get(
        "/servers",
        response_model=list[ServerItem],
        summary="Server des Firewall-Managements lesen",
        description="Alle Server nach Name. Braucht ein Token mit Leserecht.",
        responses={
            401: {"description": "Token fehlt oder ist falsch"},
            404: {"description": "API aus (kein Token konfiguriert)"},
            429: {"description": "Zu viele Fehlversuche von dieser Adresse"},
        },
    )
    def list_servers() -> list[ServerItem]:
        return [
            ServerItem(
                id=server.id,
                name=server.name,
                addresses=list(server.ip_addresses),
                network=server.network,
                vlan=server.vlan,
                team=server.team,
                products=server.products,
                applications=server.applications,
                rules=server.rule_count,
                kind=server.kind,
                net_type=server.net_type,
                owner=server.owner,
                tenants=server.net_tenants,
            )
            for server in repository.list_servers()
        ]

    return router
