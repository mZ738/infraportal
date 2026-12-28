"""Patch-Suche über alle Server (seit 3.59.0): Wo ist ein Patch installiert, wo fehlt er.

Zwei Quellen je Server, beide aus der vollen Abfrage:

- die Bewertung des Clients des Configuration Manager (SCCM), Klasse ``CCM_UpdateStatus``: jedes
  Update, das der letzte Scan des Clients bewertet hat, mit „installiert“ oder „fehlt“;
- die Liste von Windows selbst (``Get-HotFix``): nur installierte Patches, und deutlich weniger.

Sagt keine der beiden etwas zu einem Patch, heißt das nicht „fehlt“: Ein kumulatives Update
ersetzt seine Vorgänger, und der Client bewertet nur, was sein Katalog für den Server kennt.
Deshalb steht dann „nicht gefunden“, mit Build und Revision des Servers daneben.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

SOURCE_SCCM = "sccm"
SOURCE_HOTFIX = "hotfix"
SOURCE_TITLES = {SOURCE_SCCM: "SCCM", SOURCE_HOTFIX: "Windows"}
MAX_PATCHES = 3000
"""So viele bewertete Updates nimmt das Portal je Server an."""
MAX_HOTFIXES = 2000

STATUS_MISSING = "missing"
STATUS_NOT_FOUND = "not_found"
STATUS_INSTALLED = "installed"
STATUS_NO_DATA = "no_data"
STATUSES = (STATUS_MISSING, STATUS_NOT_FOUND, STATUS_INSTALLED, STATUS_NO_DATA)
STATUS_TITLES = {
    STATUS_MISSING: "fehlt",
    STATUS_NOT_FOUND: "nicht gefunden",
    STATUS_INSTALLED: "installiert",
    STATUS_NO_DATA: "keine Daten",
}

SCOPE_MISSING = "missing"
SCOPE_DEPLOYED = "deployed"
SCOPE_ALL = "all"
SCOPES = (SCOPE_MISSING, SCOPE_DEPLOYED, SCOPE_ALL)
"""Auswahl der Übersicht ohne Suchtext (seit 3.64.0)."""
SCOPE_TITLES = {
    SCOPE_MISSING: "Fehlt auf einem Server",
    SCOPE_DEPLOYED: "Bereitgestellt",
    SCOPE_ALL: "Alle gemeldeten",
}


def in_scope(patch: PatchSummary, scope: str) -> bool:
    if scope == SCOPE_MISSING:
        return patch.missing > 0
    if scope == SCOPE_DEPLOYED:
        return patch.deployed > 0
    return True


_ARTICLE = re.compile(r"^(?:KB)?\s*(\d{4,9})$", re.IGNORECASE)


def article_of(text: str) -> str:
    """Nummer des Artikels aus „KB5143580“ oder „5143580“; leer, wenn die Eingabe keine ist."""
    match = _ARTICLE.match(text.strip())
    return match.group(1) if match else ""


@dataclass(frozen=True)
class Patch:
    """Ein Patch an einem Server, aus einer der beiden Quellen."""

    source: str
    article: str
    title: str
    installed: bool
    installed_on: str = ""
    """Datum aus ``Get-HotFix`` (JJJJ-MM-TT); der Client des Configuration Manager nennt keines."""
    scanned_at: datetime | None = None
    """Zeitpunkt des Scans, der den Patch bewertet hat (nur SCCM)."""

    @property
    def kb(self) -> str:
        return f"KB{self.article}" if self.article.isdigit() else self.article


@dataclass(frozen=True)
class PatchRow:
    """Zeile der Datenbank: ein Patch an einem Server."""

    system_id: int
    patch: Patch


@dataclass(frozen=True)
class PatchSummary:
    """Ein Patch in der Trefferliste der Suche nach Text."""

    article: str
    title: str
    installed: int
    """Server, die ihn als installiert melden."""
    missing: int
    """Server, deren Client ihn als fehlend bewertet."""
    deployed: int = 0
    """Server, denen er offen bereitgestellt ist (nur in der Übersicht ohne Suchtext gefüllt)."""

    @property
    def kb(self) -> str:
        return f"KB{self.article}" if self.article.isdigit() else self.article


@dataclass(frozen=True)
class ServerPatch:
    """Stand eines Patches an einem Server."""

    system_id: int
    system: str
    build: str
    status: str
    source: str = ""
    installed_on: str = ""
    scanned_at: datetime | None = None
    deployed: str = ""
    """Zustand der Bereitstellung, wenn der Patch dem Server zugewiesen und noch offen ist."""

    @property
    def status_title(self) -> str:
        return STATUS_TITLES[self.status]

    @property
    def source_title(self) -> str:
        return SOURCE_TITLES.get(self.source, "")


def server_status(
    patches: list[Patch], *, sccm_reported: bool, hotfix_reported: bool
) -> tuple[str, Patch | None]:
    """Stand an einem Server aus seinen Zeilen zu einem Artikel.

    Die Bewertung des Clients gilt vor der Liste von Windows. Nennt der Client den Artikel
    mehrfach (je Produkt ein Update), fehlt der Patch, solange eines davon fehlt.
    """
    rated = [p for p in patches if p.source == SOURCE_SCCM]
    missing = [p for p in rated if not p.installed]
    if missing:
        return STATUS_MISSING, missing[0]
    if rated:
        return STATUS_INSTALLED, rated[0]
    listed = [p for p in patches if p.source == SOURCE_HOTFIX and p.installed]
    if listed:
        return STATUS_INSTALLED, listed[0]
    if sccm_reported or hotfix_reported:
        return STATUS_NOT_FOUND, None
    return STATUS_NO_DATA, None
