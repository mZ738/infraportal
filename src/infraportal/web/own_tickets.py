"""Eigene Tickets aus Azure DevOps für „Meine Aufgaben“.

Die Anwendungen dürfen einander nicht importieren (``pyproject.toml``, Vertrag „anwendungen“).
Dieses Modul der Oberfläche liest für die Anwendung Aufgaben, was die Ticket-Übersicht schon
kann: Felder eines Tickets samt dem dort eingestellten Prioritätsfeld (``ticketboard/tickets``),
die Zustände, die als erledigt gelten (``TICKETBOARD_EXCLUDED_STATES``), und die Frist je
Priorität, ab der ein Ticket als liegengeblieben gilt. Die Fälligkeit steht im selben Feld wie
dort: dem Feld der Anbindung (``AZDO_FIELD_DUE_DATE``).

Sortiert wird hier, ohne den heutigen Tag: nach Fälligkeit (ohne Datum zuletzt), dann nach
Priorität, dann nach letzter Änderung. Gruppen und Marken („überfällig“, „liegengeblieben“)
rechnet die Anwendung Aufgaben beim Anzeigen aus den Angaben am Ticket.

Gelesen wird mit dem **eigenen** Zugriffstoken der Person (``[System.AssignedTo] = @Me``). Ohne
eigenes Token fragt das Portal nicht: Mit dem gemeinsamen wäre ``@Me`` das technische Konto.

Ein Zwischenspeicher je Person hält das Ergebnis wenige Minuten, einen Fehler kürzer, damit die
Seite nicht bei jedem Aufruf auf Azure DevOps wartet. Er gilt nur für das Token, mit dem gelesen
wurde: Nach dem Entfernen fragt das Portal nicht mehr und zeigt nichts Gemerktes, nach dem
Wechsel liest es neu. Erkannt wird das Token an einer Prüfsumme über den verschlüsselt
gespeicherten Wert (der bei jedem Speichern anders aussieht), nicht an der Uhrzeit. Auf Seite
und Protokoll steht nie die Meldung von Azure DevOps, nur Typ und Status.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, tzinfo
from typing import Protocol

from ..config import Settings
from ..db import Database, utc_now
from ..devopsaccounts import DevopsAccounts
from ..integrations.azuredevops.client import AzureDevOpsError
from ..integrations.azuredevops.config import AzureDevOpsConfig
from ..tasklinks import (
    OWN_DUE_UNKNOWN,
    OWN_DUE_UNSET,
    OWN_FAILED,
    OWN_MISSING,
    OWN_REJECTED,
    OwnTicket,
    OwnTickets,
)
from ..ticketboard.config import BoardSettings
from ..ticketboard.tickets import (
    FIELD_ASSIGNED,
    FIELD_CHANGED,
    FIELD_ID,
    FIELD_PROJECT,
    FIELD_STATE,
    FIELD_TITLE,
    FIELD_TYPE,
    Ticket,
    parse_ticket,
    wiql_string,
)

logger = logging.getLogger(__name__)

SHOWN = 50
"""So viele Tickets zeigt der Abschnitt höchstens."""
READ_MAX = 5000
"""So viele liest ein Abruf höchstens; sortiert und gekürzt wird danach. Gelesen wird in
Blöcken (``MAX_IDS_PER_CALL`` je Anfrage „Get Work Items Batch“, das teilt der Client). Bis
2026-12-23 lag die Grenze bei einem Block von 200: Wer mehr offene Tickets hatte, sah ein
überfälliges nicht, wenn es lange niemand angefasst hatte. Die Grenze hier ist nur noch ein
Schutz vor einer endlosen Abfrage."""
KEEP_SECONDS = 180.0
ERROR_KEEP_SECONDS = 60.0
"""Nach einem Fehler so lange nicht erneut fragen: Die Seite wartete sonst jedes Mal."""
FIELDS_KEEP_SECONDS = 3600.0
"""Ob es Prioritäts- und Fälligkeitsfeld in der Sammlung gibt, ändert sich selten."""
MAX_USERS = 500
"""Mehr Einträge hält der Zwischenspeicher nicht; die ältesten fallen weg."""
_REJECTED = frozenset({203, 401, 403})
"""Ein ungültiges Token beantwortet Azure DevOps mit 401 oder 403, teils mit 203 und einer
Anmeldeseite."""
# Den Anfang der Meldung schreibt der Client des Portals selbst (azuredevops/client.py); was
# Azure DevOps dazu sagt, steht dahinter und wird hier nicht gelesen.
_STATUS = re.compile(r"Azure DevOps antwortete mit HTTP ([0-9]{3})(?![0-9])")
_READ_FIELDS = (FIELD_ID, FIELD_TITLE, FIELD_PROJECT, FIELD_TYPE, FIELD_STATE, FIELD_CHANGED)


class OwnClient(Protocol):
    """Was der Abruf vom Client braucht; ``AzureDevOpsClient`` kann es."""

    def field_names(self) -> set[str]: ...

    def query_ids(self, wiql: str, top: int | None = None) -> list[int]: ...

    def work_item_fields(self, ids: list[int], fields: list[str]) -> list[dict[str, object]]: ...


def can_read(client: object) -> bool:
    """Kann dieser Client die eigenen Tickets einer Person lesen (Abfrage, Felder, Token je
    Person)? Ein Client, der nur anlegt, kann es nicht."""
    return all(
        callable(getattr(client, name, None))
        for name in ("with_pat", "field_names", "query_ids", "work_item_fields")
    )


def build_wiql(excluded_states: tuple[str, ...]) -> str:
    """Offene Tickets der Person, der das Token gehört; zuletzt geänderte zuerst, damit bei
    sehr vielen die jüngsten gelesen werden."""
    clauses = [f"[{FIELD_ASSIGNED}] = @Me"]
    if excluded_states:
        states = ", ".join(wiql_string(name) for name in excluded_states)
        clauses.append(f"[{FIELD_STATE}] NOT IN ({states})")
    where = "\n    AND ".join(clauses)
    return f"SELECT [{FIELD_ID}]\nFROM WorkItems\nWHERE {where}\nORDER BY [{FIELD_CHANGED}] DESC"


def priority_rank(board: BoardSettings) -> Callable[[str], tuple[int, int]]:
    """Reihenfolge der Prioritäten: wie die Ticket-Übersicht sie führt, die mit der kürzesten
    Frist zuerst (bei gleicher Frist in der eingetragenen Reihenfolge). Tickets ohne Priorität
    oder mit einer, die dort nicht steht, kommen danach."""
    known = {
        name.casefold(): (days, index) for index, (name, days) in enumerate(board.days_by_priority)
    }
    last = (max((days for days, _ in known.values()), default=0) + 1, 0)
    return lambda priority: known.get(priority.strip().casefold(), last)


class OwnTicketReader:
    """``OwnTicketSource`` der Anwendung Aufgaben (``tasklinks.py``)."""

    def __init__(
        self,
        shared: object,
        accounts: DevopsAccounts,
        database: Database,
        config: AzureDevOpsConfig,
        board: BoardSettings,
        *,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = utc_now,
        zone: tzinfo | None = None,
    ) -> None:
        self._shared = shared
        self._accounts = accounts
        self._db = database
        self._config = config
        # Ein Tag, das Tickets aus der Übersicht nimmt, gilt hier nicht: Es sind die eigenen.
        self._board = replace(board, excluded_tag="")
        self._rank = priority_rank(board)
        self._due_field = config.due_date_field
        # In dieser Zeitzone wird aus einem Zeitpunkt ein Tag (wie in der Ticket-Übersicht).
        self._zone: tzinfo = zone or UTC
        self._clock = clock
        self._now = now
        self._lock = threading.Lock()
        self._known: dict[int, tuple[float, str, OwnTickets]] = {}
        self._fields: tuple[float, bool, bool] | None = None

    def forget(self, user_id: int) -> None:
        with self._lock:
            self._known.pop(user_id, None)

    def _token_mark(self, user_id: int) -> str | None:
        """Woran der Zwischenspeicher das hinterlegte Token erkennt; None ohne Token. Der
        verschlüsselte Wert verlässt diese Funktion nicht."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT secret, url FROM user_devops_tokens WHERE user_id = ?", (user_id,)
            ).fetchone()
        if row is None:
            return None
        return hashlib.sha256(f"{row['url']}\n{row['secret']}".encode()).hexdigest()

    def __call__(self, user_id: int) -> OwnTickets:
        account = self._token_mark(user_id)
        if account is None:
            self.forget(user_id)
            return OwnTickets(problem=OWN_MISSING)
        moment = self._clock()
        with self._lock:
            entry = self._known.get(user_id)
        # Gemerkt wird je Token: Ein neu eingetragenes hat eine andere Prüfsumme.
        if entry is not None and entry[1] == account:
            keep = ERROR_KEEP_SECONDS if entry[2].problem else KEEP_SECONDS
            if moment - entry[0] < keep:
                return entry[2]
        result = self._read(user_id, moment)
        if result.problem == OWN_MISSING:
            self.forget(user_id)
            return result
        with self._lock:
            self._known[user_id] = (moment, account, result)
            while len(self._known) > MAX_USERS:
                del self._known[min(self._known, key=lambda uid: self._known[uid][0])]
        return result

    def _read(self, user_id: int, moment: float) -> OwnTickets:
        try:
            client = self._accounts.client_for(user_id, self._shared)
        except AzureDevOpsError as exc:
            # Adresse seit dem Eintragen geändert oder Token nicht lesbar (devopsaccounts.py).
            logger.warning(
                "Eigene Tickets: Zugriffstoken von Benutzer %d nicht verwendbar (%s)",
                user_id,
                type(exc).__name__,
            )
            return OwnTickets(problem=OWN_REJECTED, read_at=self._now())
        if client is self._shared or not getattr(client, "personal", False):
            # Zwischen den beiden Blicken entfernt: nie mit dem gemeinsamen Token fragen.
            return OwnTickets(problem=OWN_MISSING)
        try:
            return self._fetch(client, moment)  # type: ignore[arg-type]
        except AzureDevOpsError as exc:
            found = _STATUS.match(str(exc))
            status = int(found.group(1)) if found else 0
            logger.warning(
                "Eigene Tickets von Benutzer %d nicht lesbar (%s, HTTP %s)",
                user_id,
                type(exc).__name__,
                status or "-",
            )
            return OwnTickets(
                problem=OWN_REJECTED if status in _REJECTED else OWN_FAILED,
                status=status,
                read_at=self._now(),
            )

    def _known_fields(self, client: OwnClient, moment: float) -> tuple[bool, bool]:
        """Gibt es das Prioritätsfeld, gibt es das Feld für die Fälligkeit? Eine Anfrage für
        beide; ohne eingestelltes Feld für die Fälligkeit ist die zweite Antwort nein."""
        with self._lock:
            entry = self._fields
        if entry is None or moment - entry[0] >= FIELDS_KEEP_SECONDS:
            names = client.field_names()
            entry = (
                moment,
                self._board.priority_field in names,
                bool(self._due_field) and self._due_field in names,
            )
            with self._lock:
                self._fields = entry
        return entry[1], entry[2]

    def _fetch(self, client: OwnClient, moment: float) -> OwnTickets:
        board = self._board
        fields: list[str] = list(_READ_FIELDS)
        # Ein Feld, das es in der Sammlung nicht gibt, lehnt Azure DevOps mit der ganzen
        # Anfrage ab (wie in ticketboard/sync.py): dann ohne Priorität, ohne Fälligkeit.
        has_priority, has_due = self._known_fields(client, moment)
        if has_priority:
            fields.append(board.priority_field)
        due_field = self._due_field if has_due else ""
        if due_field and due_field not in fields:
            fields.append(due_field)
        ids = client.query_ids(build_wiql(board.excluded_states), top=READ_MAX + 1)
        capped = len(ids) > READ_MAX
        found: list[Ticket] = []
        for item in client.work_item_fields(ids[:READ_MAX], fields):
            ticket = parse_ticket(item, board, due_field, self._zone)
            if ticket is not None:
                found.append(ticket)
        # Drei stabile Durchgänge: zuletzt geändert, darüber Priorität, darüber Fälligkeit.
        found.sort(key=lambda ticket: ticket.changed, reverse=True)
        found.sort(key=lambda ticket: self._rank(ticket.priority))
        found.sort(key=lambda ticket: (ticket.due is None, ticket.due or date.max))
        return OwnTickets(
            tickets=tuple(
                OwnTicket(
                    id=ticket.id,
                    title=ticket.title,
                    state=ticket.state,
                    priority=ticket.priority,
                    url=(
                        self._config.work_item_url(ticket.project, ticket.id)
                        if ticket.project
                        else self._config.work_item_url_without_project(ticket.id)
                    ),
                    due=ticket.due,
                    changed_on=ticket.changed.astimezone(self._zone).date(),
                    stale_after=board.threshold(ticket.priority),
                )
                for ticket in found[:SHOWN]
            ),
            total=len(found),
            capped=capped,
            read_at=self._now(),
            no_due="" if due_field else OWN_DUE_UNKNOWN if self._due_field else OWN_DUE_UNSET,
        )


def own_reader(
    shared: object, accounts: DevopsAccounts | None, database: Database, settings: Settings
) -> OwnTicketReader | None:
    """Der Leser für „Meine Aufgaben“; ``None`` ohne Anbindung, ohne Token je Person oder mit
    einem Client, der nicht lesen kann."""
    if not settings.azure_devops or accounts is None or not can_read(shared):
        return None
    return OwnTicketReader(
        shared,
        accounts,
        database,
        settings.azure_devops,
        settings.ticketboard,
        zone=settings.display_timezone,
    )
