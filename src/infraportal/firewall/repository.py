"""Datenzugriff für Server und Firewall-Regeln.

``Repository`` setzt sich aus drei Teilen unter
``repositories/`` zusammen: Server (``servers.py``), Regeln (``rules.py``) und Tickets zu
Regeln (``rule_tickets.py``); Modelle und Fehler stehen in ``models.py``. Aufrufer nutzen
weiter nur diese Klasse.
"""

from __future__ import annotations

from ..db import Database
from .repositories.rule_tickets import RuleTicketsMixin
from .repositories.rules import RulesMixin
from .repositories.servers import ServersMixin


class Repository(ServersMixin, RulesMixin, RuleTicketsMixin):
    """Server, Regeln und Regel-Tickets einer Datenbank; jede Methode öffnet ihre eigene
    Verbindung bzw. Transaktion."""

    def __init__(self, database: Database) -> None:
        self._db = database

    @property
    def database(self) -> Database:
        """Für die Sammelbearbeitung (firewall/bulk.py, seit 3.46.0)."""
        return self._db
