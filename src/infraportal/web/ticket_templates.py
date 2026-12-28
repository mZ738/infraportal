"""Ticket-Vorlagen im Editor der Verwaltung: prüfen und die mitgelieferte Fassung holen.

Hier und nicht in ``runtime_settings``, weil beides in die Anwendungen greift; der Kern der
Einstellungen kennt nur die Schlüssel der Vorlagen.
"""

from __future__ import annotations

from ..adcompare.targets import default_text as adcompare_default
from ..adcompare.targets import load_target_template
from ..certificates.ticket_template import default_text as certificate_default
from ..certificates.ticket_template import load_template
from ..env import ConfigError
from ..firewall.config import default_text as firewall_default
from ..firewall.config import load_firewall_template
from ..integrations.azuredevops.template import TicketTemplate
from ..runtime_settings import ADCOMPARE_TEMPLATE_KEY, CERT_TEMPLATE_KEY, FIREWALL_TEMPLATE_KEY


def validate_template(key: str, text: str | None) -> TicketTemplate:
    """Dieselbe Prüfung wie beim Start, für den Editor im Portal. Ohne Text die mitgelieferte."""
    if key == CERT_TEMPLATE_KEY:
        return load_template(text)
    if key == FIREWALL_TEMPLATE_KEY:
        return load_firewall_template(text)
    if key == ADCOMPARE_TEMPLATE_KEY:
        return load_target_template(text)
    raise ConfigError(f"Unbekannte Ticket-Vorlage: {key}")


def default_template(key: str) -> str:
    """Der mitgelieferte Text der Vorlage, solange im Portal keiner gespeichert ist."""
    if key == ADCOMPARE_TEMPLATE_KEY:
        return adcompare_default()
    return certificate_default() if key == CERT_TEMPLATE_KEY else firewall_default()
