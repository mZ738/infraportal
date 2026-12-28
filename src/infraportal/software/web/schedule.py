"""Software: Zeitpunkt eines Starts und Installationsfenster je Server (seit 3.45.0).

Bis 3.58 stand das in ``install``; seit 3.59.0 teilen es sich die Installation eines Produkts
und die eines Updates über den SCCM-Client (``patches``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from ... import fielderrors
from ...db import utc_now
from ..deploy import SCHEDULE_AT, SCHEDULE_NOW
from ..windows import MAX_WAIT, InstallWindow, window_for
from .context import SoftwareContext


class When(Protocol):
    """Zeitpunkt aus dem Formular."""

    @property
    def when(self) -> str: ...

    @property
    def at(self) -> str: ...


@dataclass(frozen=True)
class ServerWindow:
    environment: str
    window: InstallWindow
    next_start: datetime
    """Nächster erlaubter Start in UTC; jetzt, wenn das Fenster offen ist."""

    @property
    def open_now(self) -> bool:
        return self.next_start <= utc_now()


Recheck = Callable[[int, datetime], datetime | None]
Timing = tuple[list[datetime | None], Recheck | None, str]


class Scheduling:
    def __init__(self, ctx: SoftwareContext) -> None:
        self._ctx = ctx
        self._windows = ctx.settings.software.windows
        self._zone = ctx.settings.display_timezone
        self.max_hours = int(MAX_WAIT.total_seconds() // 3600)

    @property
    def configured(self) -> bool:
        return bool(self._windows)

    def server_windows(self, system_ids: list[int]) -> dict[int, ServerWindow]:
        environments = self._ctx.environments()
        now = utc_now()
        result: dict[int, ServerWindow] = {}
        for system_id in system_ids:
            environment = environments.get(system_id, "")
            window = window_for(self._windows, environment)
            result[system_id] = ServerWindow(
                environment, window, window.next_start(now, self._zone)
            )
        return result

    def window_open(self, system_ids: list[int]) -> Callable[[int, datetime], bool]:
        """Prüfung „ist das Fenster dieses Servers zum Zeitpunkt offen“ (Neustart nach einem
        Update, seit 3.59.0); die Fenster gelten wie beim Anlegen des Auftrags."""
        zone = self._zone
        by_system = {key: value.window for key, value in self.server_windows(system_ids).items()}

        def check(system_id: int, moment: datetime) -> bool:
            window = by_system.get(system_id)
            return window is not None and window.contains(moment, zone)

        return check

    def parse_at(self, text: str) -> datetime | None:
        """Datum und Uhrzeit in der Zeitzone der Anzeige, als UTC; None = unlesbar."""
        try:
            local = datetime.fromisoformat(text)
        except ValueError:
            return None
        if local.tzinfo is not None:
            return None
        return local.replace(tzinfo=self._zone).astimezone(UTC)

    def schedule_for(
        self, fields: When, servers: list, is_admin: bool
    ) -> Timing | fielderrors.FormError:
        """Frühester Start je Server, Prüfung beim Start und Text fürs Protokoll; oder Fehler."""
        zone = self._zone
        max_hours = self.max_hours
        local_datetime = self._ctx.local_datetime
        now = utc_now()
        latest = now + MAX_WAIT
        found = self.server_windows([system.id for system in servers])

        def listed(chosen: list) -> str:
            text = ", ".join(system.name for system in chosen[:5])
            return text + (" …" if len(chosen) > 5 else "")

        if fields.when == SCHEDULE_NOW:
            if not is_admin:
                return fielderrors.FormError.one("when", "„Sofort“ dürfen nur Admins wählen.")
            closed = [system for system in servers if not found[system.id].open_now]
            summary = "sofort"
            if closed:
                summary += f", außerhalb des Fensters: {listed(closed)}"
            return [None] * len(servers), None, summary
        if fields.when == SCHEDULE_AT:
            moment = self.parse_at(fields.at)
            if moment is None:
                return fielderrors.FormError.one("when", "Bitte Datum und Uhrzeit angeben.")
            if moment < now - timedelta(minutes=1) or moment > latest:
                return fielderrors.FormError.one(
                    "when",
                    f"Der Zeitpunkt muss zwischen jetzt und {max_hours} Stunden ab jetzt liegen.",
                )
            outside = [
                system for system in servers if not found[system.id].window.contains(moment, zone)
            ]
            if outside:
                return fielderrors.FormError.one(
                    "when", f"Der Zeitpunkt liegt außerhalb des Fensters von {listed(outside)}."
                )
            start = moment if moment > now else None
            return [start] * len(servers), None, f"ab {local_datetime(moment)}"
        late = [system for system in servers if found[system.id].next_start > latest]
        if late:
            return fielderrors.FormError.one(
                "when",
                f"Das Fenster öffnet nicht innerhalb von {max_hours} Stunden: {listed(late)}.",
            )
        starts = [
            None if found[system.id].open_now else found[system.id].next_start for system in servers
        ]
        by_system = {system.id: found[system.id].window for system in servers}

        def recheck(system_id: int, moment: datetime) -> datetime | None:
            window = by_system[system_id]
            return None if window.contains(moment, zone) else window.next_start(moment, zone)

        first = min((start for start in starts if start is not None), default=None)
        # Ohne eingerichtete Fenster wie bis 3.44: kein Zusatz im Protokoll.
        summary = ""
        if self._windows:
            now_count = starts.count(None)
            if first is None:
                summary = "im nächsten Fenster, sofort"
            elif now_count:
                summary = (
                    f"im nächsten Fenster, {now_count} sofort, übrige ab {local_datetime(first)}"
                )
            else:
                summary = f"im nächsten Fenster, ab {local_datetime(first)}"
        return starts, recheck, summary
