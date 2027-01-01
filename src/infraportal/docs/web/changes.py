"""Dokumentation: Änderungsanträge ansehen, annehmen, ablehnen, zurückziehen.

Ist für einen Ordner „Änderungen gibt die Leitung frei“ eingestellt, speichert das Formular
„Bearbeiten“ den Text aller anderen als Antrag (``edit.py``). Annehmen schreibt den Text als
neue Version im Namen der Person, die ihn vorgeschlagen hat, und nur auf den Stand, den die Seite
gezeigt hat.
"""

from __future__ import annotations

import threading

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import people, teamscope
from ...db import utc_now
from ...repository import Session
from ...shared import keep
from ...ui.kit import SessionDep, posted
from ..notify import KIND_CHANGE_REQUEST, KIND_CHANGED, Notice
from ..store import ConflictError, StoreError, diff
from ..workflow import CHANGE_ACCEPTED, CHANGE_REJECTED, CHANGE_WITHDRAWN, Change
from .common import PREFIX, href
from .context import DocsContext


def create_router(ctx: DocsContext) -> APIRouter:
    router = APIRouter()
    store = ctx.store
    flow = ctx.flow
    # Entscheiden und Schreiben gehören zusammen: Zwei gleichzeitige Klicks schreiben nicht doppelt.
    deciding = keep(ctx.database.path, "docs.changes.lock", threading.Lock)

    def found(change_id: int) -> Change:
        change = flow.change(change_id)
        if change is None or not teamscope.allows(change.team):
            raise StarletteHTTPException(status_code=404)
        return change

    def parts_of(change: Change) -> tuple[str, ...]:
        return tuple(change.doc_path.split("/"))

    @router.get("/change/{change_id:int}")
    def show(request: Request, session: SessionDep, change_id: int) -> Response:
        return page(request, session, found(change_id))

    def page(
        request: Request,
        session: Session,
        change: Change,
        *,
        error: str = "",
        note: str = "",
        status_code: int = 200,
    ) -> Response:
        try:
            current = store.read(parts_of(change))
        except StoreError:
            raise StarletteHTTPException(status_code=404) from None
        return ctx.render(
            request,
            "change.html",
            session,
            change=change,
            rel=change.doc_path,
            digest=current.digest,
            error=error,
            note=note,
            status_code=status_code,
            lines=diff(current.text, change.text) if change.is_open else [],
            outdated=change.is_open and current.digest != change.base_digest,
            may_decide=session.user.leads(change.team),
            may_withdraw=change.author_id == session.user.id,
        )

    @router.post("/change/{change_id:int}")
    async def decide(request: Request, session: SessionDep, change_id: int) -> Response:
        fields = await posted(request, session, "action", "note", "digest", max_fields=5)

        def handle() -> Response:
            change = found(change_id)
            parts = parts_of(change)
            back = f"{PREFIX}/change/{change.id}"
            action = fields["action"]
            note = " ".join(fields["note"].split())
            now = utc_now()
            me = session.user
            if action == "withdraw":
                if change.author_id != me.id:
                    raise StarletteHTTPException(status_code=403)
                with deciding:
                    done = flow.decide(change.id, CHANGE_WITHDRAWN, me.username, note, now)
                return RedirectResponse(
                    back + ("?msg=withdrawn" if done else "?msg=decided"), status_code=303
                )
            if action not in ("accept", "reject") or not me.leads(change.team):
                raise StarletteHTTPException(status_code=403)
            if action == "reject":
                with deciding:
                    done = flow.decide(change.id, CHANGE_REJECTED, me.username, note, now)
                if done:
                    ctx.note(request, session, "Änderungsantrag ablehnen", change.doc_path)
                task = ctx.announce(
                    [change.author_id] if done and change.author_id not in (None, me.id) else [],
                    Notice(
                        KIND_CHANGE_REQUEST,
                        ctx.today().isoformat(),
                        f"Änderungsantrag abgelehnt: {change.doc_title}",
                        f"{me.label} hat deinen Änderungsantrag abgelehnt.",
                        note or "ohne Begründung",
                        back,
                    ),
                )
                return RedirectResponse(
                    back + ("?msg=rejected" if done else "?msg=decided"),
                    status_code=303,
                    background=task,
                )
            # Erst schreiben, dann vermerken: Scheitert das Schreiben, bleibt der Antrag offen.
            with deciding:
                if not found(change.id).is_open:
                    return RedirectResponse(back + "?msg=decided", status_code=303)
                try:
                    store.save(parts, change.text, change.author, expected=fields["digest"])
                except ConflictError:
                    error = (
                        "Nicht angenommen: Das Dokument wurde geändert, seit du diese Seite"
                        " geöffnet hast. Der Vergleich zeigt den Antrag jetzt gegen den neuen"
                        " Stand."
                    )
                    return page(request, session, change, error=error, note=note, status_code=409)
                except StoreError as exc:
                    error = f"Nicht angenommen: {exc}"
                    return page(request, session, change, error=error, note=note, status_code=409)
                flow.decide(change.id, CHANGE_ACCEPTED, me.username, note, now)
            name = people.names(ctx.database).text
            comment = f"Antrag von {name(change.author)}, freigegeben von {name(me.username)}"
            if change.comment:
                comment += f": {change.comment}"
            doc = ctx.record(change.author, parts, comment[:200])
            if doc is not None:
                # Die Freigabe durch die Leitung ist die Prüfung des Inhalts.
                ctx.review.confirm(doc, None, by=me.username, today=ctx.today(), now=now)
            ctx.note(request, session, "Änderungsantrag annehmen", change.doc_path)
            watchers = [
                user_id
                for user_id in {*flow.watcher_ids(change.doc_id), change.author_id}
                if user_id is not None and user_id != me.id
            ]
            task = ctx.announce(
                watchers,
                Notice(
                    KIND_CHANGED,
                    ctx.today().isoformat(),
                    f"Dokument geändert: {change.doc_title}",
                    f"{me.label} hat einen Änderungsantrag von {name(change.author)} angenommen.",
                    change.comment or change.doc_title,
                    f"{PREFIX}/{change.doc_id}",
                ),
            )
            return RedirectResponse(href(parts) + "?msg=accepted", status_code=303, background=task)

        return await run_in_threadpool(handle)

    return router
