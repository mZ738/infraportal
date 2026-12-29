"""Server / Systeme: Befunde als geklärt markieren und wieder öffnen (seit 3.63.0).

Für „Unerwarteter Neustart“ und „Geplante Aufgabe fehlgeschlagen“ (``cleared.py``). Schreiben
darf die Rolle „Benutzer“; jede Änderung steht im Änderungsprotokoll.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...alertnotes import CLEARED, AlertNote, AlertNotes, NotClearableError
from ...config import SYSTEMS_APP
from ...db import utc_now
from ...repository import Session
from ...ui.kit import SessionDep, posted, require_write
from ..checks import RESTART_DAYS
from ..cleared import KIND_RESTART, KIND_TASK, KIND_TITLES, MAX_NAME, MAX_REASON, ClearedStore
from ..models import SystemRecord
from .common import PREFIX
from .context import SystemsContext

ALERT_NAMES = {KIND_RESTART: "UnerwarteterNeustart", KIND_TASK: "GeplanteAufgabeFehlgeschlagen"}
"""Die Regeln des Monitorings zu den beiden Befunden (monitoring/rules.py)."""


def create_router(ctx: SystemsContext, store: ClearedStore, notes: AlertNotes) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository
    note = ctx.note

    def mark(
        request: Request,
        session: Session,
        system: SystemRecord,
        kind: str,
        name: str,
        raw_reason: str,
    ) -> AlertNote:
        """Klärt den Befund bis zu seinem jüngsten Ereignis; ``NotClearableError`` ohne Ereignis."""
        now = utc_now()
        if kind == KIND_RESTART:
            # Der jüngste unerwartete Neustart im Fenster der Prüfung.
            events = repository.restart_events(now - timedelta(days=RESTART_DAYS), system.id).get(
                system.id, []
            )
            moments = [e.occurred_at for e in events if e.event_id in (41, 6008)]
            if not moments:
                raise NotClearableError("Es gibt keinen unerwarteten Neustart mehr zu klären")
            until = max(moments)
        else:
            task = next(
                (t for t in repository.tasks(system.id).get(system.id, []) if t.path == name),
                None,
            )
            if task is None or task.last_result is None:
                raise NotClearableError("Zu dieser Aufgabe gibt es kein Ergebnis mehr zu klären")
            until = task.last_run or now
        reason = " ".join(raw_reason.split())[:MAX_REASON]
        store.mark(system.id, kind, name, until, by=session.user.username, now=now, reason=reason)
        what = KIND_TITLES[kind] + (f" {name}" if name else "")
        note(
            request,
            session,
            "Befund als geklärt markieren",
            f"{system.name}: {what}, bis {until:%d.%m.%Y %H:%M} UTC",
        )
        match = {"server_id": str(system.id)} | ({"task": name} if kind == KIND_TASK else {})
        return AlertNote(
            CLEARED,
            session.user.username,
            alertname=ALERT_NAMES[kind],
            match=match,
            reason=reason,
        )

    def from_alert(
        request: Request, session: Session, labels: Mapping[str, str], reason: str
    ) -> AlertNote:
        """Seit 5.0.0: dasselbe aus der Alarmliste, der Befund steht in den Labels."""
        kind = next(k for k, alert in ALERT_NAMES.items() if alert == labels.get("alertname"))
        number = labels.get("server_id", "")
        if not (number.isascii() and number.isdigit() and len(number) <= 9):
            raise NotClearableError("Der Alarm nennt keinen Server aus dem Bestand")
        try:
            system = ctx.load(int(number))
        except StarletteHTTPException:
            raise NotClearableError("Der Server steht nicht mehr im Bestand") from None
        name = labels.get("task", "")[:MAX_NAME] if kind == KIND_TASK else ""
        return mark(request, session, system, kind, name, reason)

    for alertname in ALERT_NAMES.values():
        notes.offer(alertname, ctx.settings.app(SYSTEMS_APP), from_alert)

    @router.post("/systems/{system_id}/clear")
    async def clear(request: Request, system_id: int, session: SessionDep) -> Response:
        """Markiert einen Befund als geklärt (bis zum jüngsten Ereignis) oder öffnet ihn wieder."""
        require_write(request)
        fields = await posted(request, session, "kind", "name", "reason", "reopen")

        def handle() -> Response:
            system = ctx.load(system_id)
            kind, name = fields["kind"], fields["name"][:MAX_NAME]
            if kind not in KIND_TITLES or (kind == KIND_RESTART and name):
                raise StarletteHTTPException(status_code=404)
            what = KIND_TITLES[kind] + (f" {name}" if name else "")
            anchor = "aufgaben" if kind == KIND_TASK else "pruefungen"
            target = f"{PREFIX}/systems/{system.id}"
            if fields["reopen"] == "1":
                if store.reopen(system.id, kind, name):
                    note(request, session, "Befund wieder öffnen", f"{system.name}: {what}")
                return RedirectResponse(f"{target}?msg=cleared_off#{anchor}", status_code=303)
            try:
                hint = mark(request, session, system, kind, name, fields["reason"])
            except NotClearableError:
                raise StarletteHTTPException(status_code=404) from None
            # Hinweis an die Ziele des Alarms, solange er noch aktiv ist.
            notes.announce(hint)
            return RedirectResponse(f"{target}?msg=cleared_on#{anchor}", status_code=303)

        return await run_in_threadpool(handle)

    return router
