"""Ticket-Übersicht: was die Module der Oberfläche von create_app bekommen."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.responses import Response

from ...repository import Session
from ..leadtime import LeadRepository
from ..people import Person
from ..sync import BoardSync
from ..tickets import Rated


@dataclass(frozen=True)
class BoardContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    zone: ZoneInfo
    sync: BoardSync | None
    """None ohne Anbindung an Azure DevOps."""
    leads: LeadRepository
    render: Callable[..., Response]
    """(Anfrage, Sitzung, Filter, Reiter, people=…, rows=…, note=…, everything=…) → die Seite
    mit einem Reiter; gerechnet wird nur, was er zeigt. ``everything`` reicht einen schon
    bewerteten Stand weiter, damit eine Anfrage nur einmal bewertet."""
    rated_tickets: Callable[[], list[Rated]]
    """Der gespeicherte Stand, bewertet für heute: nur was seine Frist erreicht hat oder dessen
    Termin vorbei ist."""
    with_people: Callable[..., tuple[dict[int, Person], list[Rated], str]]
    """(Filter, Tickets, limit=…) → Personen der Tickets, die Tickets nach dem Personenfilter
    und ein Hinweis; ``limit`` = höchste Zahl der Tickets."""
    note: Callable[[Request, Session, str, str], None]
    """(Anfrage, Sitzung, Aktion, Ziel) → Eintrag im Änderungsprotokoll; in den Modulen
    ``log``."""
    work_item_url: Callable[[str, int], str]
    """(Projekt, Nummer) → Adresse des Tickets in Azure DevOps; leer ohne Anbindung."""
    today: Callable[[], date]
