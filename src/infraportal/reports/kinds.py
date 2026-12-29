"""Die Berichte als Arten: Titel, Adresse, nötige Anwendung und ob es einen Teamfilter gibt.

Abonnements und Anmerkungen speichern den Schlüssel einer Art.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote

from ..config import REPORTS_APP, TICKETBOARD_APP, VULNERABILITIES_APP
from .period import Period

SUMMARY, OVERVIEW = "zusammenfassung", "uebersicht"
VULN, TICKETS = "schwachstellen", "tickets"


@dataclass(frozen=True)
class Kind:
    key: str
    title: str
    path: str
    """Pfad unter der Anwendung Berichte."""
    app: str = ""
    """Anwendung, die der Benutzer dafür außerdem öffnen dürfen muss."""
    by_team: bool = True

    def href(self, period: Period, team: str = "") -> str:
        """Adresse im Portal, mit Zeitraum und Teamfilter."""
        return f"/{REPORTS_APP}{self.path}?{period.query}{team_query(team)}"


KINDS = {
    kind.key: kind
    for kind in (
        Kind(SUMMARY, "Management-Summary", "/zusammenfassung"),
        Kind(OVERVIEW, "Übersicht", "/"),
        Kind(VULN, "Schwachstellenbericht", "/schwachstellen", VULNERABILITIES_APP),
        # Azure DevOps führt Tickets je Projekt; ein Team haben sie nicht.
        Kind(TICKETS, "Ticketbericht", "/tickets", TICKETBOARD_APP, by_team=False),
    )
}


def team_query(team: str) -> str:
    return f"&team={quote(team)}" if team else ""
