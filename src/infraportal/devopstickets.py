"""Ein Ticket in Azure DevOps anlegen: der gemeinsame Ablauf aller Anwendungen.

Tickets, Zertifikate, Firewall und AD-Vergleich legen Tickets an. Gemeinsam ist der Weg: Zugang
der Person holen, senden, Ergebnis festhalten. Hier steht er einmal:

- ``personal_client`` holt den Zugang. Ohne eigenes Zugriffstoken (``OwnTokenRequired``) und mit
  einem nicht lesbaren entsteht ``TicketNotCreated`` mit dem Statuscode für die Antwort: 403
  ohne Token, sonst 502. Azure DevOps wurde dann nicht gefragt, im Änderungsprotokoll steht nichts.
- ``send`` sendet. Je angelegtem Ticket steht ein Eintrag mit der Nummer im Änderungsprotokoll,
  je Fehlschlag einer mit dem Grund (``TicketLog``).
- Der Grund ist für die Person bestimmt: die Meldung von ``AzureDevOpsError``, also HTTP-Status
  und Meldung von Azure DevOps, nie Zugriffstoken oder Kopfzeilen. Wer nach dem Senden umleitet,
  legt ihn in ``REASONS`` ab und zeigt ihn auf der nächsten Seite (``explain``).

Was eine Anwendung mit der Nummer macht (am Zertifikat, an der Regel, in der Liste „Angelegt“
speichern) und wie sie eine doppelte Anlage verhindert, bleibt bei ihr.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from .audit import AuditLog
from .audit import note as audit_note
from .devopsaccounts import OwnTokenRequired
from .env import ConfigError
from .integrations.azuredevops.client import AzureDevOpsError

STATUS_NO_TOKEN = 403
"""Die Person hat kein eigenes Zugriffstoken: Sie darf so nicht anlegen."""
STATUS_FAILED = 502
"""Azure DevOps hat abgelehnt oder ist nicht erreichbar, oder das Token ist nicht lesbar."""
FAILED = "fehlgeschlagen"
"""Ergebnis im Änderungsprotokoll, wenn kein Ticket entstand."""
_MAX_SUBJECT = 80
"""Bei einem Fehlschlag gekürzt, damit der Grund in die 200 Zeichen des Protokolls passt."""
_MAX_NUMBERS = 120


class TicketNotCreated(AzureDevOpsError):  # noqa: N818 - gehört zu den Fehlern der Anbindung
    """Es ist kein Ticket entstanden; die Meldung ist der Grund für die Person."""

    def __init__(self, reason: str, *, status: int = STATUS_FAILED) -> None:
        super().__init__(reason)
        self.status = status

    @property
    def token_missing(self) -> bool:
        return self.status == STATUS_NO_TOKEN


@dataclass(frozen=True)
class TicketLog:
    """Einträge im Änderungsprotokoll zu einer Aktion. ``write`` bekommt Ziel und Ergebnis."""

    write: Callable[[str, str], None]

    def created(self, number: int, subject: str) -> None:
        self.write(f"#{number} {subject}", "ok")

    def failed(self, subject: str, reason: str) -> None:
        self.write(f"{subject[:_MAX_SUBJECT]} ({reason})", FAILED)


NO_LOG = TicketLog(lambda target, outcome: None)
"""Ohne Änderungsprotokoll: Zeitplan und API (das technische Konto) und Tests."""


def request_log(request: Any, audit: AuditLog | None, actor: str, action: str) -> TicketLog:
    """Einträge im Namen der Person, die die Anfrage gestellt hat."""

    def write(target: str, outcome: str) -> None:
        audit_note(request, audit, actor, action, target=target, outcome=outcome)

    return TicketLog(write)


def personal_client[C](access: Callable[[], C | None]) -> C | None:
    """Der Zugang, mit dem die Person anlegt; ``access`` ist die Regel der Anwendung dafür (nur
    das eigene Zugriffstoken, kein Rückfall auf das gemeinsame). None liefert sie nur ohne
    Portal: Dann gilt der Zugang, den die Anwendung selbst hat."""
    try:
        return access()
    except OwnTokenRequired as exc:
        raise TicketNotCreated(str(exc), status=STATUS_NO_TOKEN) from None
    except AzureDevOpsError as exc:  # das eigene Zugriffstoken ist nicht lesbar
        raise TicketNotCreated(str(exc)) from None


def send[T](
    log: TicketLog,
    subject: str,
    call: Callable[[], T],
    *,
    number: Callable[[T], int] | None = None,
    created: str | None = None,
) -> T:
    """Ruft ``call`` auf, das ein Ticket anlegt, und hält das Ergebnis fest.

    ``subject`` beschreibt das Ticket im Änderungsprotokoll („unter #12: Titel“), ``created``
    ersetzt es nach Erfolg (etwa mit der Zahl der Bilder). ``number`` holt die Ticketnummer aus
    dem Ergebnis, wenn ``call`` mehr liefert als sie. Jeder Fehlschlag wird zu
    ``TicketNotCreated``; eine ungültige Vorlage (``ConfigError``) zählt dazu.
    """
    try:
        result = call()
    except TicketNotCreated:
        raise
    except (AzureDevOpsError, ConfigError) as exc:
        log.failed(subject, str(exc))
        raise TicketNotCreated(str(exc)) from None
    found = number(result) if number is not None else result
    if not isinstance(found, int):
        raise TypeError("send: Ergebnis ohne Ticketnummer")
    log.created(found, subject if created is None else created)
    return result


def number_list(numbers: Iterable[int], limit: int = _MAX_NUMBERS) -> str:
    """„#101 bis #103, #107“: Nummern als Bereiche, damit viele in einen Eintrag passen; nach
    ``limit`` Zeichen endet die Liste mit „…“."""
    parts: list[str] = []
    start = last = None
    for value in [*sorted(set(numbers)), None]:
        if value is not None and last is not None and value == last + 1:
            last = value
            continue
        if start is not None:
            parts.append(f"#{start}" if start == last else f"#{start} bis #{last}")
        start = last = value
    text = ", ".join(parts)
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(",", 1)[0] + " …"


class Reasons:
    """Merkt den Grund eines Fehlschlags, bis die nächste Seite ihn zeigt.

    Nach dem Senden leiten Firewall und AD-Vergleich um. Der Grund geht nicht in die Adresse: Dort
    stünde er im Verlauf des Browsers, und jeder Text aus einer Adresse erschiene als Meldung des
    Portals. In der Adresse steht nur ein zufälliger Schlüssel; er gilt für diese Person und zehn
    Minuten. Nach einem Neustart des Portals fehlt der Grund; er steht im Änderungsprotokoll.
    """

    TTL_SECONDS = 600.0
    MAX_ENTRIES = 500

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[float, int, str]] = {}

    def put(self, user_id: int, reason: str) -> str:
        key = secrets.token_urlsafe(12)
        now = self._clock()
        with self._lock:
            for old in [k for k, (until, _, _) in self._entries.items() if until < now]:
                del self._entries[old]
            while len(self._entries) >= self.MAX_ENTRIES:
                del self._entries[next(iter(self._entries))]
            self._entries[key] = (now + self.TTL_SECONDS, user_id, reason)
        return key

    def get(self, user_id: int, key: str) -> str:
        with self._lock:
            found = self._entries.get(key)
        if found is None or found[1] != user_id or found[0] < self._clock():
            return ""
        return found[2]


REASONS = Reasons()
REASON_PARAM = "grund"
"""Name des Schlüssels in der Adresse der Seite, die den Grund zeigt."""


def failed_query(user_id: int, error: AzureDevOpsError) -> str:
    """„grund=…“ für die Adresse, auf die nach einem Fehlschlag umgeleitet wird."""
    return f"{REASON_PARAM}={REASONS.put(user_id, str(error))}"


def explain(flash: tuple[str, str] | None, user_id: int | None, key: str) -> tuple[str, str] | None:
    """Hängt an die Meldung „Ticket nicht angelegt“ den Grund an; ohne gemerkten Grund den
    Hinweis, wo er steht."""
    if flash is None:
        return None
    reason = REASONS.get(user_id, key) if user_id is not None and key else ""
    if not reason:
        return flash[0], f"{flash[1]} Der Grund steht im Änderungsprotokoll."
    return flash[0], f"{flash[1]} Grund: {reason.rstrip('.')}."
