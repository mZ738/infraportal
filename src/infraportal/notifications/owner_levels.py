"""Alarme der Server, für die man verantwortlich ist (seit 3.66.0): wie viel davon ankommt.

Person und Vertretung eines Servers (``systems/owners.py``) bekommen seine Alarme an ihr
Standardziel. Jede Person stellt hier ein, ob kritisch und Warnung (Vorgabe), nur kritisch oder
keine. Ohne Zeile in ``owner_alert_levels`` gilt die Vorgabe.
"""

from __future__ import annotations

from dataclasses import dataclass

from starlette.exceptions import HTTPException

from ..config import SYSTEMS_APP, Settings
from ..db import Database
from .pages import Owner

LEVEL_WARNING, LEVEL_CRITICAL, LEVEL_OFF = "warning", "critical", "off"
LEVEL_TITLES = {
    LEVEL_WARNING: "Kritisch und Warnung",
    LEVEL_CRITICAL: "Nur kritisch",
    LEVEL_OFF: "Keine",
}


def level(database: Database, user_id: int) -> str:
    with database.connect() as conn:
        row = conn.execute(
            "SELECT level FROM owner_alert_levels WHERE user_id = ?", (user_id,)
        ).fetchone()
    return row["level"] if row else LEVEL_WARNING


def set_level(database: Database, user_id: int, value: str) -> None:
    if value not in LEVEL_TITLES:
        raise ValueError("Unbekannte Stufe")
    with database.transaction() as conn:
        if value == LEVEL_WARNING:
            conn.execute("DELETE FROM owner_alert_levels WHERE user_id = ?", (user_id,))
        else:
            conn.execute(
                "INSERT INTO owner_alert_levels (user_id, level) VALUES (?, ?)"
                " ON CONFLICT (user_id) DO UPDATE SET level = excluded.level",
                (user_id, value),
            )


@dataclass(frozen=True)
class ServerAlerts:
    """Abschnitt „Alarme meiner Server“ unter Benachrichtigungen (wie ``TaskSwitches``)."""

    database: Database
    settings: Settings
    action: str = "Alarme meiner Server einstellen"
    flash: str = "notif_servers_saved"
    tab: str = "meine-server"
    sync: bool = True

    def shown(self, owner: Owner) -> bool:
        return (
            self.settings.is_enabled(SYSTEMS_APP)
            and not owner.is_target
            and owner.recipient is not None
            and owner.recipient.can_see(SYSTEMS_APP)
        )

    def current(self, owner: Owner) -> str | None:
        """Gewählte Stufe; None blendet den Abschnitt aus."""
        return level(self.database, owner.user_id) if self.shown(owner) else None  # type: ignore[arg-type]

    def save(self, owner: Owner, fields: dict[str, str]) -> str:
        value = fields.get("level", "")
        if value not in LEVEL_TITLES:
            raise HTTPException(status_code=400)
        set_level(self.database, owner.user_id, value)  # type: ignore[arg-type]
        return LEVEL_TITLES[value]
