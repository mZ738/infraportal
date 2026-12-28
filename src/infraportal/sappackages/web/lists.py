"""Listen: Namen, Reihenfolge, neue und gelöschte Checklisten (seit 4.6.0)."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...repository import Session
from ...security import tokens_equal
from ...ui.kit import SessionDep, form_str, recorded, require_write
from ..models import MAX_LIST_NAME, MAX_LISTS
from .common import PREFIX
from .context import WebContext

MAX_POSITION = 999


@dataclass(frozen=True)
class Row:
    """Eine Zeile der Seite, wie sie angezeigt oder abgeschickt wurde."""

    key: str
    name: str
    position: str
    count: int = 0
    remove: bool = False


def _name(raw: str) -> str:
    return " ".join(raw.split())


def _position(raw: str) -> int:
    text = raw.strip()
    if not (text.isascii() and text.isdigit() and 0 < int(text) <= MAX_POSITION):
        raise ValueError(f"Reihenfolge: eine Zahl von 1 bis {MAX_POSITION}")
    return int(text)


def check(rows: list[Row], new: str, known: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """Prüft die abgeschickte Seite; gibt die verbleibenden Listen in neuer Reihenfolge
    (Schlüssel → Name) und die Namen neuer Listen zurück. Fehler als ``ValueError``."""
    if sorted(row.key for row in rows) != sorted(known):
        raise ValueError("Die Listen haben sich inzwischen geändert. Bitte die Seite neu laden.")
    kept: list[tuple[int, int, str, str]] = []
    for index, row in enumerate(rows):
        if row.remove:
            if row.count:
                raise ValueError(
                    f"„{known[row.key]}“ hat noch {row.count} Punkte und lässt sich nicht löschen."
                )
            continue
        name = _name(row.name)
        if not name:
            raise ValueError("Jede Checkliste braucht einen Namen.")
        if len(name) > MAX_LIST_NAME:
            raise ValueError(f"Ein Name hat höchstens {MAX_LIST_NAME} Zeichen.")
        kept.append((_position(row.position), index, row.key, name))
    added = [_name(new)] if _name(new) else []
    if added and len(added[0]) > MAX_LIST_NAME:
        raise ValueError(f"Ein Name hat höchstens {MAX_LIST_NAME} Zeichen.")
    names = [name for *_, name in kept] + added
    seen: set[str] = set()
    for name in names:
        if name.casefold() in seen:
            raise ValueError(f"„{name}“ steht doppelt da.")
        seen.add(name.casefold())
    if len(names) > MAX_LISTS:
        raise ValueError(f"Höchstens {MAX_LISTS} Checklisten.")
    return {key: name for *_, key, name in sorted(kept)}, added


def create_router(ctx: WebContext) -> APIRouter:
    repository = ctx.repository
    router = APIRouter()

    def shown() -> list[Row]:
        counts = repository.list_counts()
        return [
            Row(key, name, str(position), counts.get(key, 0))
            for position, (key, name) in enumerate(repository.lists().items(), start=1)
        ]

    def page(
        request: Request,
        session: Session,
        rows: list[Row],
        new: str = "",
        error: str = "",
    ) -> Response:
        return ctx.render(
            request,
            "lists.html",
            session,
            rows=rows,
            new=new,
            error=error,
            max_name=MAX_LIST_NAME,
            max_position=MAX_POSITION,
            status_code=400 if error else 200,
        )

    @router.get("/lists", response_class=HTMLResponse)
    def show(request: Request, session: SessionDep) -> Response:
        return page(request, session, shown())

    @router.post("/lists")
    async def save(request: Request, session: SessionDep) -> Response:
        require_write(request)
        async with request.form(max_files=0, max_fields=4 * MAX_LISTS + 4) as form:
            if not tokens_equal(form_str(form.get("csrf_token")), session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            keys = [form_str(value) for value in form.getlist("key")]
            names = [form_str(value) for value in form.getlist("name")]
            positions = [form_str(value) for value in form.getlist("position")]
            removed = {form_str(value) for value in form.getlist("remove")}
            new = form_str(form.get("new"))

        def handle() -> Response:
            if not (len(keys) == len(names) == len(positions)) or len(keys) > MAX_LISTS:
                raise StarletteHTTPException(status_code=400)
            known = repository.lists()
            counts = repository.list_counts()
            rows = [
                Row(key, name, position, counts.get(key, 0), key in removed)
                for key, name, position in zip(keys, names, positions, strict=True)
            ]
            try:
                kept, added = check(rows, new, known)
            except ValueError as exc:
                return page(request, session, rows, new, str(exc))
            gone = [key for key in known if key not in kept]
            changes = [
                *(f"{known[key]} → {name}" for key, name in kept.items() if known[key] != name),
                *(f"neu: {name}" for name in added),
                *(f"gelöscht: {known[key]}" for key in gone),
            ]
            if list(kept) != [key for key in known if key in kept]:
                changes.append("Reihenfolge: " + ", ".join(kept.values()))
            if changes:
                target = "; ".join(changes)
                audited = target if len(target) <= 500 else target[:499] + "…"
                try:
                    with recorded(ctx.note, request, session, "SAP-Package-Listen ändern", audited):
                        repository.save_lists(kept, added, gone)
                except ValueError:  # inzwischen hat eine zu löschende Liste Punkte bekommen
                    return RedirectResponse(f"{PREFIX}/lists?msg=in_use", status_code=303)
            return RedirectResponse(f"{PREFIX}/lists?msg=saved", status_code=303)

        return await run_in_threadpool(handle)

    return router
