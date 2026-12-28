"""Felder eines Typs in Azure DevOps (seit 4.2.0, Spezialfunktionen)."""

from __future__ import annotations

from ..integrations.azuredevops.client import AzureDevOpsError
from .tree import TicketClient


def known_fields(client: TicketClient, project: str, work_item_type: str) -> frozenset[str]:
    """Referenznamen in Kleinschreibung. Gibt es den Typ im Projekt nicht, nennt die Meldung ihn."""
    try:
        items = client.type_fields(project, work_item_type)
    except AzureDevOpsError as exc:
        raise AzureDevOpsError(
            f"Typ „{work_item_type}“ im Projekt {project} nicht lesbar: {exc}"
        ) from None
    return frozenset(
        str(item["referenceName"]).casefold() for item in items if item.get("referenceName")
    )
