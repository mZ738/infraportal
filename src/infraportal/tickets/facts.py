"""Angaben zu Tickets für die Anwendung Aufgaben (seit 3.55.0): Typ, Status, Mandant und wem das
Ticket zugewiesen ist, wie die Anwendung Tickets sie zeigt.

Gelesen wird beim Öffnen einer Aufgabe, nur für deren Tickets, und nichts davon gespeichert. Ein
kurzer Zwischenspeicher hält die Angaben zwei Minuten; nach einem Fehler fragt das Portal eine
Minute lang nicht erneut, damit die Seite nicht jedes Mal auf das Zeitlimit wartet.

Seit 3.59.0 sagt ``TicketFacts.closed``, ob das Ticket erledigt oder geschlossen ist: nach der
Kategorie seines Zustands in Azure DevOps („Resolved“ oder „Completed“), die je Projekt und Typ
eine Stunde gemerkt wird. Liefert der Server keine Kategorie, entscheidet der Name des Zustands.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence

from ..integrations.azuredevops.client import AzureDevOpsError
from ..integrations.azuredevops.config import MAX_WORK_ITEM_ID
from ..tasklinks import TicketFacts
from .tree import TicketClient, parse_item

logger = logging.getLogger("infraportal.tickets")
KEEP_SECONDS = 120.0
PAUSE_SECONDS = 60.0
MAX_IDS = 200
"""So viele Nummern liest eine Anfrage an Azure DevOps höchstens."""
CLOSED_CATEGORIES = frozenset({"resolved", "completed"})
"""Kategorien eines Zustands, die als erledigt oder geschlossen gelten; „Removed“ nicht."""
CLOSED_NAMES = frozenset({"closed", "done", "resolved", "geschlossen", "erledigt", "gelöst"})
"""Annahme für Server ohne Kategorien: Zustände mit diesen Namen gelten als erledigt."""
STATES_KEEP_SECONDS = 3600.0


class TicketFactsCache:
    """Liest Angaben zu Tickets und hält sie kurz. ``tenants`` liefert die Vorschlagsliste
    „Mandant“; ein Tag mit einem dieser Namen gilt als Mandant."""

    def __init__(
        self,
        client: TicketClient,
        tenants: Callable[[], list[str]],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._tenants = tenants
        self._clock = clock
        self._lock = threading.Lock()
        self._known: dict[int, tuple[float, TicketFacts | None]] = {}
        self._paused_until = 0.0
        self._states: dict[tuple[str, str], tuple[float, dict[str, str]]] = {}

    def _closed(self, project: str, kind: str, state: str, now: float) -> bool:
        """Ist ein Ticket in diesem Zustand erledigt oder geschlossen?"""
        if not state:
            return False
        key = (project.casefold(), kind.casefold())
        with self._lock:
            entry = self._states.get(key)
        if entry is None or now - entry[0] >= STATES_KEEP_SECONDS:
            categories: dict[str, str] = {}
            reader = getattr(self._client, "type_states", None)
            if reader is not None and project and kind:
                try:
                    categories = {
                        name.casefold(): category.casefold()
                        for name, category in reader(project, kind)
                    }
                except AzureDevOpsError as exc:
                    logger.warning("Zustände von %s nicht lesbar (%s)", kind, exc)
            entry = (now, categories)
            with self._lock:
                self._states[key] = entry
        category = entry[1].get(state.casefold(), "")
        if category:
            return category in CLOSED_CATEGORIES
        return state.casefold() in CLOSED_NAMES

    def __call__(self, ids: Sequence[int]) -> dict[int, TicketFacts] | None:
        wanted = sorted({n for n in ids if 1 <= n <= MAX_WORK_ITEM_ID})[:MAX_IDS]
        if not wanted:
            return {}
        now = self._clock()
        with self._lock:
            fresh = {
                n: entry[1]
                for n in wanted
                if (entry := self._known.get(n)) is not None and now - entry[0] < KEEP_SECONDS
            }
            paused = now < self._paused_until
        missing = [n for n in wanted if n not in fresh]
        if missing and paused:
            return None
        if missing:
            try:
                items = self._client.work_items(missing)
            except AzureDevOpsError as exc:
                # Die Meldung des Clients enthält keine Zugangsdaten (azuredevops/client.py).
                logger.warning("Angaben zu Tickets nicht lesbar (%s)", exc)
                with self._lock:
                    self._paused_until = now + PAUSE_SECONDS
                return None
            names = {name.casefold(): name for name in self._tenants()}
            read: dict[int, TicketFacts | None] = dict.fromkeys(missing)
            for item in items:
                node = parse_item(item)
                if node is None or node.id not in read:
                    continue
                read[node.id] = TicketFacts(
                    title=node.title,
                    type=node.type,
                    state=node.state,
                    tenants=tuple(
                        names[tag.casefold()] for tag in node.tags if tag.casefold() in names
                    ),
                    assigned_to=node.assigned_to,
                    closed=self._closed(node.project, node.type, node.state, now),
                )
            with self._lock:
                for number, facts in read.items():
                    self._known[number] = (now, facts)
                # Abgelaufenes fällt weg, damit der Speicher nicht wächst.
                self._known = {
                    n: entry for n, entry in self._known.items() if now - entry[0] < KEEP_SECONDS
                }
            fresh.update(read)
        return {n: facts for n, facts in fresh.items() if facts is not None}
