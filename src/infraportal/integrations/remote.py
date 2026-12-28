"""Ergebnis und Gründe einer Abfrage auf einem Server, gleich für WinRM und SSH.

Bis 3.70.x in ``systems/inventory.py``. Fehlermeldungen der Bibliotheken werden auf einen Grund
und eine gekürzte, bereinigte Meldung abgebildet, nie ungefiltert gespeichert.
"""

from __future__ import annotations

from dataclasses import dataclass

MAX_ERROR_LENGTH = 300
MAX_REMOTE_LENGTH = 120
"""Rohtext eines Fehlers vom Server, höchstens so lang und nur die erste Zeile."""

REASON_NO_ACCOUNT = "no_account"
REASON_UNRESOLVABLE = "unresolvable"
REASON_BLOCKED = "blocked"
REASON_UNREACHABLE = "unreachable"
REASON_TIMEOUT = "timeout"
REASON_TLS = "tls"
REASON_AUTH = "auth_failed"
REASON_ACCESS = "access_denied"
REASON_QUERY = "query_failed"
REASON_HOSTKEY = "hostkey"
REASON_TITLES = {
    REASON_NO_ACCOUNT: "Kein Konto hinterlegt",
    REASON_UNRESOLVABLE: "Name nicht auflösbar",
    REASON_BLOCKED: "Adresse nicht erlaubt",
    REASON_UNREACHABLE: "Nicht erreichbar",
    REASON_TIMEOUT: "Zeitüberschreitung",
    REASON_TLS: "Zertifikat des Servers abgelehnt",
    REASON_AUTH: "Anmeldung abgelehnt",
    REASON_ACCESS: "Keine Berechtigung",
    REASON_QUERY: "Abfrage fehlgeschlagen",
    REASON_HOSTKEY: "Hostschlüssel geändert",
}


@dataclass(frozen=True)
class Outcome:
    """Ergebnis einer Abfrage: Daten bei Erfolg, sonst Grund und gekürzte Meldung."""

    payload: dict | None = None
    reason: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.payload is not None


def clean(text: str) -> str:
    """Eine Zeile, höchstens ``MAX_ERROR_LENGTH`` Zeichen."""
    return " ".join(text.split())[:MAX_ERROR_LENGTH]


def remote_text(text: str) -> str:
    """Rohtext eines Fehlers vom Server (WS-Management, PowerShell) für die Anzeige.

    Nur die erste nicht leere Zeile, höchstens ``MAX_REMOTE_LENGTH`` Zeichen: Danach folgen bei
    PowerShell Fundstelle und Befehlszeile, und die zeigt das Portal nicht.
    """
    first = next((line for line in text.splitlines() if line.strip()), "")
    cleaned = " ".join(first.split())
    if len(cleaned) <= MAX_REMOTE_LENGTH:
        return cleaned
    return cleaned[: MAX_REMOTE_LENGTH - 1].rstrip() + "…"
