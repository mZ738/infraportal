"""Bereitgestellte Updates aus dem Client des Configuration Manager (SCCM), seit 3.59.0.

Der Client führt auf jedem Server Buch über die Updates, die dem Server zugewiesen sind und noch
fehlen (WMI, ``root\\ccm\\ClientSDK``, Klasse ``CCM_SoftwareUpdate``): dieselbe Liste wie im
Softwarecenter. Die Abfrage des Servers liest sie mit; das Portal braucht dafür keinen Zugang
zum Server des Configuration Manager. Diese Anwendung zeigt nur an; die Installation eines
bereitgestellten Updates liegt in ``software/patchdeploy.py``.

Die Zustände stehen in der Beschreibung der Klasse bei Microsoft („CCM_SoftwareUpdate Client WMI
Class“, Eigenschaft ``EvaluationState``); die Namen dort beginnen mit ``ciJobState``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

MAX_UPDATES = 500
"""So viele Updates nimmt das Portal je Server an."""

STATE_TITLES = {
    0: "noch nicht begonnen",
    1: "verfügbar",
    2: "eingereiht",
    3: "wird geprüft",
    4: "Download wird vorbereitet",
    5: "wird heruntergeladen",
    6: "wartet auf Installation",
    7: "wird installiert",
    8: "Neustart nötig",
    9: "Neustart zwingend nötig",
    10: "wartet auf Neustart",
    11: "wird überprüft",
    12: "installiert",
    13: "Fehler",
    14: "wartet auf Wartungsfenster",
    15: "wartet auf Anmeldung",
    16: "wartet auf Abmeldung",
    17: "wartet auf Anmeldung (Auftrag)",
    18: "wartet auf erneute Verbindung",
    19: "Abmeldung nötig",
    20: "wartet auf ein anderes Update",
    21: "wartet auf neuen Versuch",
    22: "wartet auf Ende des Präsentationsmodus",
    23: "wartet auf Abstimmung mit anderen Servern",
}
STATE_ERROR = 13
RESTART_STATES = frozenset({8, 9, 10})
"""Installiert, aber erst nach einem Neustart wirksam."""
BUSY_STATES = frozenset({7, 11, 12}) | RESTART_STATES
"""Die Installation läuft oder ist durch; die Frist ist dann kein Hinweis mehr."""


@dataclass(frozen=True)
class PendingUpdate:
    """Ein Update, das dem Server zugewiesen ist und noch fehlt."""

    update_id: str
    article: str
    name: str
    state: int | None
    deadline: datetime | None
    available_at: datetime | None
    restart_deadline: datetime | None
    error_code: int | None
    percent: int | None
    url: str

    @property
    def kb(self) -> str:
        """„KB5143580“, wenn das Update einen Artikel der Knowledge Base nennt."""
        return f"KB{self.article}" if self.article.isascii() and self.article.isdigit() else ""

    @property
    def state_title(self) -> str:
        if self.state is None:
            return "unbekannt"
        return STATE_TITLES.get(self.state, f"Zustand {self.state}")

    @property
    def restart_needed(self) -> bool:
        return self.state in RESTART_STATES

    @property
    def failed(self) -> bool:
        return self.state == STATE_ERROR

    @property
    def error_label(self) -> str:
        """Fehlercode wie im Protokoll des Clients, z. B. 0x80240022; leer ohne Fehler."""
        return f"0x{self.error_code:08X}" if self.error_code else ""

    @property
    def link(self) -> str:
        """Adresse „Weitere Informationen“ des Updates; nur https, sonst leer."""
        return self.url if self.url.startswith("https://") else ""

    def deadline_reached(self, now: datetime) -> bool:
        """Die Frist ist vorbei und die Installation hat noch nicht begonnen."""
        return self.deadline is not None and self.deadline <= now and self.state not in BUSY_STATES


@dataclass(frozen=True)
class UpdateCount:
    """Offene Updates eines Servers für den Patch-Stand."""

    total: int = 0
    restart: int = 0
    """Installiert, warten auf den Neustart."""
    failed: int = 0
    due: int = 0
    """Frist erreicht, Installation noch nicht begonnen."""

    @property
    def urgent(self) -> bool:
        """Ein Fehler oder eine erreichte Frist: Jetzt muss jemand hinsehen."""
        return bool(self.failed or self.due)

    @property
    def reason(self) -> str:
        """Begründung für den Patch-Stand, z. B. „3 bereitgestellte Updates offen (SCCM), davon
        1 mit Fehler.“"""
        if self.total == 1:
            text = "1 bereitgestelltes Update offen (SCCM)"
        else:
            text = f"{self.total} bereitgestellte Updates offen (SCCM)"
        parts = []
        if self.failed:
            parts.append(f"{self.failed} mit Fehler")
        if self.due:
            parts.append(f"{self.due} mit erreichter Frist")
        if self.restart:
            parts.append(f"{self.restart} installiert, Neustart nötig")
        return text + (", davon " + ", ".join(parts) if parts else "") + "."
