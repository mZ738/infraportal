"""Was die Router von create_app bekommen."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from fastapi import Request

from ...db import Database
from ...tasklinks import Resolved
from ...ui.kit import Note, Render
from ..repository import PackageRepository


@dataclass(frozen=True, slots=True)
class WebContext:
    database: Database
    repository: PackageRepository
    render: Render
    note: Note
    tenant_choices: Callable[[], list[str]]
    """Vorschlagsliste „Mandant“."""
    system_choices: Callable[[], list[str]]
    """Vorschlagsliste „SAP-System“: gepflegte Einträge, SIDs der Anwendung SAP, verwendete."""
    ticket_url: Callable[[int], str]
    """Adresse eines Tickets; leer ohne Anbindung an Azure DevOps."""
    tasks_of: Callable[[Request, Iterable[int]], dict[int, Resolved]]
    """Name und Adresse der Aufgaben, die der Benutzer sehen darf; andere fehlen."""
