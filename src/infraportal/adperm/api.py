"""AD-Berechtigungen: Endpunkte der zentralen API (/api/v1/adperm/…)."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from .repository import AdRepository


class OrderItem(BaseModel):
    id: int = Field(description="Laufende Nummer des Auftrags")
    created_at: datetime = Field(description="Zeitpunkt (UTC)")
    action: str = Field(description="ADD oder REMOVE")
    username: str = Field(description="Kontoname des Benutzers im AD")
    display_name: str = Field(description="Anzeigename im AD")
    tenant: str = Field(description="Mandant")
    tenant_number: str = Field(description="Mandant-Nr")
    ad_group: str = Field(description="AD-Gruppe")
    actor: str = Field(description="Portal-Benutzer, der den Auftrag gesendet hat")
    start_user: str = Field(description="AD-Kontoname des Auslösers (StartUser der CSV)")
    csv_file: str = Field(description="Datei, in die der Auftrag geschrieben wurde")


def create_read_router(repository: AdRepository) -> APIRouter:
    router = APIRouter()

    @router.get(
        "/orders",
        response_model=list[OrderItem],
        summary="Aufträge der AD-Berechtigungen lesen",
        description=(
            "Die neuesten zuerst. Zeigt, was beantragt wurde; umgesetzt wird es von der "
            "Anwendung, die die CSV-Dateien abholt. Braucht ein Token mit Leserecht."
        ),
        responses={
            401: {"description": "Token fehlt oder ist falsch"},
            404: {"description": "API aus (kein Token konfiguriert)"},
            429: {"description": "Zu viele Fehlversuche von dieser Adresse"},
        },
    )
    def list_orders(
        limit: int = Query(200, ge=1, le=5000, description="Höchstens so viele Aufträge"),
    ) -> list[OrderItem]:
        return [
            OrderItem(
                id=o.id,
                created_at=o.created_at,
                action=o.action,
                username=o.username,
                display_name=o.display_name,
                tenant=o.tenant,
                tenant_number=o.tenant_number,
                ad_group=o.ad_group,
                actor=o.actor,
                start_user=o.start_user,
                csv_file=o.csv_file,
            )
            for o in repository.orders(limit)
        ]

    return router
