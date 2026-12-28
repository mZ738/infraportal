"""Software: Endpunkte der zentralen API (/api/v1/software/…), nur lesend (seit 1.44.0)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from .repository import SoftwareRepository

_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"description": "Token fehlt oder ist falsch"},
    404: {"description": "API aus (kein Token konfiguriert)"},
    429: {"description": "Zu viele Fehlversuche von dieser Adresse"},
}


class ProductItem(BaseModel):
    id: int = Field(description="Nummer des Produkts im Portal")
    name: str = Field(description="Name des Produkts")
    folder: str = Field(description="Ordner mit den Installern")
    available: str = Field(description="Höchste Version im Ordner, leer ohne lesbare Datei")
    kind: str = Field(description="Art der Datei: msi, nsis, inno, installshield oder exe")
    file_name: str = Field(description="Datei mit der höchsten Version")
    assigned: bool = Field(description="Zuordnung zur installierten Software wirksam")
    installed_on: int = Field(description="Zahl der Server mit dieser Software")
    updates: int = Field(description="Zahl der Server mit älterer Version")
    scanned_at: datetime | None = Field(description="Zuletzt eingelesen (UTC)")
    scan_error: str = Field(description="Grund, wenn der Ordner nicht lesbar war")


class UpdateItem(BaseModel):
    system_id: int = Field(description="Nummer des Servers in Server / Systeme")
    system: str = Field(description="Name des Servers")
    product_id: int = Field(description="Nummer des Produkts")
    product: str = Field(description="Name des Produkts")
    installed_name: str = Field(description="Anzeigename der installierten Anwendung")
    installed: str = Field(description="Installierte Version")
    available: str = Field(description="Verfügbare Version")
    file_name: str = Field(description="Datei mit der verfügbaren Version")


def create_read_router(repository: SoftwareRepository) -> APIRouter:
    router = APIRouter()

    @router.get(
        "/products",
        response_model=list[ProductItem],
        summary="Software-Produkte lesen",
        description="Alle Produkte nach Name. Braucht ein Token mit Leserecht.",
        responses=_RESPONSES,
    )
    def list_products() -> list[ProductItem]:
        counts = repository.counts()
        items = []
        for product in repository.list_products():
            latest = product.latest
            installed_on, updates = counts.get(product.id, (0, 0))
            items.append(
                ProductItem(
                    id=product.id,
                    name=product.name,
                    folder=product.folder,
                    available=latest.version if latest else "",
                    kind=latest.kind if latest else "",
                    file_name=latest.file_name if latest else "",
                    assigned=product.is_assigned,
                    installed_on=installed_on,
                    updates=updates,
                    scanned_at=product.scanned_at,
                    scan_error=product.scan_error,
                )
            )
        return items

    @router.get(
        "/updates",
        response_model=list[UpdateItem],
        summary="Verfügbare Updates lesen",
        description=(
            "Server, auf denen eine ältere Version installiert ist als die höchste im Ordner des"
            " Produkts. Braucht ein Token mit Leserecht."
        ),
        responses=_RESPONSES,
    )
    def list_updates() -> list[UpdateItem]:
        return [
            UpdateItem(
                system_id=u.system_id,
                system=u.system,
                product_id=u.product_id,
                product=u.product,
                installed_name=u.installed_name,
                installed=u.installed,
                available=u.available,
                file_name=u.file_name,
            )
            for u in repository.updates()
        ]

    return router
