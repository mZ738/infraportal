"""Seit 3.47.0: die Schalter der Anwendung Aufgaben unter Mein Konto → Benachrichtigungen.

Tagesübersicht und Sofortnachricht bei Zuweisung je Benutzer, seit 4.9.0 dazu die eigenen
Tickets aus Azure DevOps in der Tagesübersicht (nur mit der Anbindung dafür). Gespeichert wird über
``tasks_app.state.prefs`` (``tasks.notify.PrefsStore``), ohne die Anwendung zu importieren
(Vertrag „anwendungen“ in pyproject.toml); hier steht nur, wann der Abschnitt erscheint und was
ein Formular bedeutet.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..config import TASKS_APP
from .pages import Owner


@dataclass(frozen=True)
class TaskSwitches:
    prefs: Any  # tasks.notify.PrefsStore, oder None bei abgeschalteter Anwendung
    tickets: bool = False
    """Ob das Portal eigene Tickets aus Azure DevOps lesen kann (wie die Wahl auf „Meine
    Aufgaben“); ohne das gibt es den Schalter dafür nicht."""
    action: str = "Aufgaben einstellen"
    flash: str = "notif_tasks_saved"
    tab: str = "aufgaben"
    sync: bool = False
    """Ob der Alertmanager danach abgeglichen wird (Abschnitte mit ``save``, seit 3.66.0)."""

    def shown(self, owner: Owner) -> bool:
        """Anwendung an, ein Benutzer (kein Ziel der Verwaltung), der sie sehen darf."""
        return (
            self.prefs is not None
            and not owner.is_target
            and owner.recipient is not None
            and owner.recipient.can_see(TASKS_APP)
        )

    def current(self, owner: Owner) -> Any:
        """Stand der Schalter für die Seite; None blendet den Abschnitt aus."""
        return self.prefs.get(owner.user_id) if self.shown(owner) else None

    def save(self, owner: Owner, fields: dict[str, str]) -> str:
        """Speichert die Schalter und gibt den Text fürs Änderungsprotokoll zurück. Ohne
        Anbindung für eigene Tickets bleibt deren Schalter, wie er ist, und steht nicht im Text."""
        daily = fields.get("daily") == "1"
        assign = fields.get("assign") == "1"
        tickets = fields.get("tickets") == "1" if self.tickets else None
        self.prefs.set_switches(owner.user_id, daily=daily, assign=assign, tickets=tickets)
        text = f"Tagesübersicht {'an' if daily else 'aus'}, Zuweisung {'an' if assign else 'aus'}"
        if tickets is not None:
            text += f", Tickets in der Tagesübersicht {'an' if tickets else 'aus'}"
        return text
