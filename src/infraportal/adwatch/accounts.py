"""Stand der Konten in beobachteten Gruppen: deaktiviert, lange nicht angemeldet, unbekannt.

Beides steht am Konto im AD und kommt mit den Mitgliedern; nur Anzeige, kein Alarm.

``lastLogonTimestamp`` ist ungenau: Der Domänencontroller schreibt den Wert bei einer Anmeldung nur
fort, wenn er älter ist als ``msDS-LogonTimeSyncInterval``, in der Vorgabe 14 Tage (abzüglich
eines zufälligen Anteils bis fünf Tage;
https://learn.microsoft.com/en-us/windows/win32/adschema/a-lastlogontimestamp). Die letzte
Anmeldung kann also bis zu 14 Tage jünger sein als der Wert. „Lange nicht angemeldet“ heißt ein
Konto deshalb erst, wenn die Grenze auch mit diesen Tagen überschritten ist.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from ..integrations.ldap.directory import AdUser

SYNC_DAYS = 14
DISABLED, IDLE, UNKNOWN = "deaktiviert", "inaktiv", "unbekannt"


@dataclass(frozen=True)
class AccountState:
    disabled: bool | None
    """None: nicht lesbar."""
    idle: bool | None
    """None: kein Zeitpunkt lesbar, oder das Konto hat sich nie angemeldet; das AD unterscheidet
    das nicht."""

    def matches(self, choice: str) -> bool:
        return {
            DISABLED: self.disabled is True,
            IDLE: self.idle is True,
            UNKNOWN: self.disabled is None or self.idle is None,
        }.get(choice, True)


def account_state(user: AdUser, idle_days: int, today: date) -> AccountState:
    if user.last_logon is None:
        return AccountState(user.disabled, None)
    limit = today - timedelta(days=idle_days + SYNC_DAYS)
    return AccountState(user.disabled, user.last_logon < limit)
