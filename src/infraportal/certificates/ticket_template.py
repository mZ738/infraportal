"""Ticket-Vorlage für bald ablaufende Zertifikate: mitgeliefert oder im Portal bearbeitet."""

from __future__ import annotations

from pathlib import Path

from ..integrations.azuredevops.template import TicketTemplate, parse_template, read_template_file
from ..team_term import fill

DEFAULT_TEMPLATE = Path(__file__).with_name("zertifikat-ablauf-ticket.txt")
PLACEHOLDERS = frozenset(
    {
        "ablaufdatum",
        "ablaufzeit",
        "resttage",
        "produkte",
        "name",
        "seriennummer",
        "art",
        "aussteller",
        "zweck",
        "systeme",
        "ausgestellt_fuer",
        "mandant",
        "sachgebiet",
        "verantwortlich",
        "link",
    }
)


def default_text() -> str:
    return fill(read_template_file(DEFAULT_TEMPLATE))


def load_template(text: str | None = None) -> TicketTemplate:
    """Prüft die Vorlage; ohne Text die mitgelieferte."""
    return parse_template(default_text() if text is None else text, PLACEHOLDERS)
