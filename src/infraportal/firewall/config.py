"""Einstellungen des Firewall-Managements: Ziel und Vorlage seiner Tickets in Azure DevOps."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..env import env_str
from ..integrations.azuredevops.config import load_parent_id, load_project
from ..integrations.azuredevops.target import TicketTarget
from ..integrations.azuredevops.template import TicketTemplate, parse_template, read_template_file

DEFAULT_TEMPLATE = Path(__file__).with_name("firewall-regel-ticket.txt")
HEAD_PLACEHOLDERS = frozenset({"server", "server_ip", "anzahl", "link"})
ROW_PLACEHOLDERS = frozenset(
    {
        "art",
        "quelle",
        "ziel",
        "protokoll",
        "neue_ports",
        "bisherige_ports",
        "mandant",
        "zweck",
        "formular",
    }
)


@dataclass(frozen=True)
class FirewallTicketSettings(TicketTarget):
    """Ohne Projekt gibt es keine Tickets für Firewall-Regeln. Die Vorlage wird im Portal
    bearbeitet (FIREWALL_TICKETS_TEMPLATE), ohne Eintrag gilt die mitgelieferte."""


def default_text() -> str:
    return read_template_file(DEFAULT_TEMPLATE)


def load_firewall_template(text: str | None = None) -> TicketTemplate:
    """Prüft die Vorlage; ohne Text die mitgelieferte."""
    source = default_text() if text is None else text
    return parse_template(source, HEAD_PLACEHOLDERS, ROW_PLACEHOLDERS)


def load_firewall_tickets(env: dict[str, str]) -> FirewallTicketSettings:
    template_text = env_str(env, "FIREWALL_TICKETS_TEMPLATE")
    # Beim Start prüfen, damit ein Fehler in der Vorlage nicht erst beim Lauf auffällt.
    if template_text is not None:
        load_firewall_template(template_text)
    return FirewallTicketSettings(
        project=load_project(env, "FIREWALL_TICKETS_PROJECT"),
        assigned_to=env_str(env, "FIREWALL_TICKETS_ASSIGNED_TO"),
        parent_id=load_parent_id(env, "FIREWALL_TICKETS_PARENT_ID"),
        template_text=template_text,
    )
