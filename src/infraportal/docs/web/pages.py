"""Dokumentation: Übersicht, Ordner, Dokument, Datei und Verlauf (nur lesend)."""

from __future__ import annotations

import contextlib
import mimetypes
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits, teamscope
from ...db import utc_now
from ...repository import Session
from ...tasklinks import Ref, RefNames, Resolved
from ...ui.kit import SessionDep
from ..markdown import references, render
from ..readability import LEVEL_PENDING
from ..repository import Doc, is_document
from ..store import Entry, Node, NotFoundError, StoreError, diff
from ..wordview import WORD_SUFFIX, WordError
from .common import (
    NARROW_TEXT_CHARS,
    PDF_HEADERS,
    PDF_MAGIC,
    PDF_SUFFIX,
    flagged,
    folder_values,
    href,
    rating_of,
    ratings,
    resolver,
    tag_values,
)
from .context import DocsContext


def content_disposition(kind: str, name: str) -> str:
    """Wie bei Starlettes FileResponse: Namen mit Umlauten nach RFC 6266 (``filename*``)."""
    quoted = quote(name)
    if quoted != name:
        return f"{kind}; filename*=utf-8''{quoted}"
    return f'{kind}; filename="{name}"'


def prune(nodes: tuple[Node, ...], hidden: set[str]) -> tuple[Node, ...]:
    """Der Baum ohne die archivierten Dokumente."""
    return tuple(
        Node(node.entry, prune(node.children, hidden))
        for node in nodes
        if node.entry.rel.casefold() not in hidden
    )


def create_router(ctx: DocsContext) -> APIRouter:
    router = APIRouter()
    store = ctx.store

    def frame(parts: tuple[str, ...]) -> dict[str, Any]:
        """Was jede Seite unterhalb eines Sachgebiets zeigt: Ordnerbaum und Pfad."""
        team = parts[0]
        nodes, cut = store.tree(team)
        ctx.sync(team)
        rel = "/".join(parts)
        doc = ctx.docs.by_path(rel)
        if doc is None and is_document(parts[-1]):
            # Eben erst auf der Freigabe abgelegt: nicht auf den nächsten Abgleich warten.
            ctx.sync(team, force=True)
            doc = ctx.docs.by_path(rel)
        hidden = ctx.docs.archived_paths(team)
        return {
            "doc": doc,
            "tags_form": edits.marked(tag_values(doc)) if doc else {},
            "hidden": hidden,
            "teams": ctx.teams(),
            "team": team,
            "tree": prune(nodes, hidden) if hidden else nodes,
            "tree_cut": cut,
            "trail": [(parts[i], "/".join(parts[: i + 1])) for i in range(len(parts))],
            "current": "/".join(parts),
            # „Dokument anlegen“ schlägt den Ordner vor, in dem man gerade ist.
            "new_in": "/".join(parts if store.entry(parts).is_dir else parts[:-1]),
        }

    def code_changed(session: Session, doc: Doc) -> list[tuple[Ref, Resolved | None]]:
        """Seit der letzten Prüfung geänderte Dateien im Git; ohne Namen, wo der Zugriff fehlt."""
        refs = ctx.code.changed(doc.id)
        known = RefNames(ctx.database, ctx.allowed(session)).lookup(refs)
        return [(ref, known.get(ref)) for ref in refs]

    def care_of(session: Session, doc: Doc | None) -> dict[str, Any]:
        """Was die Seite eines Dokuments zu Prüfung, Meldungen und Beobachten zeigt."""
        if doc is None:
            return {}
        me = session.user.id
        watching = ctx.flow.watches(doc.id, me)
        if watching:
            ctx.flow.seen(doc.id, me, utc_now())
        today = ctx.today()
        return {
            "today": today,
            "people": ctx.people(doc.team),
            "proposal": ctx.review.proposal(doc.parts[:-1], today),
            "votes": ctx.flow.votes(doc.id, me),
            "reports": ctx.flow.reports(doc.id),
            "open_changes": [c for c in ctx.flow.changes(doc.id) if c.is_open],
            "watching": watching,
            "approval": bool(ctx.docs.folder_settings(doc.parts[:-1]).approval),
            "may_lead": session.user.leads(doc.team),
            "machine": rating_of(ctx.docs, doc),
            "code_changed": code_changed(session, doc),
        }

    def found(parts: tuple[str, ...]) -> Entry:
        try:
            return store.entry(parts)
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None

    @router.get("/")
    def index(request: Request, session: SessionDep) -> Response:
        teams = ctx.teams()
        for team in teams:
            ctx.sync(team)
        rated = ratings(ctx.docs)
        return ctx.render(
            request,
            "index.html",
            session,
            teams=teams,
            recent=ctx.docs.recent(limit=12),
            watched=ctx.flow.watched(session.user.id),
            todo={
                "unassigned": len(ctx.docs.unassigned()),
                "overdue": len(ctx.docs.due(ctx.today() - timedelta(days=1))),
                "reports": len(ctx.flow.open_reports()),
                "changes": len(ctx.flow.open_changes()),
                "machine": len(flagged(rated)),
                "machine_of": sum(1 for _, r in rated if r.level != LEVEL_PENDING),
            },
            counts={team: len(store.children((team,))) for team in teams},
            configured=store.configured,
            reachable=store.reachable(),
        )

    @router.get("/{doc_id:int}")
    def by_number(session: SessionDep, doc_id: int) -> Response:
        """Die feste Adresse eines Dokuments (``#docs/12``): führt zu seinem heutigen Pfad."""
        doc = ctx.docs.get(doc_id)
        if doc is None or doc.missing_since is not None or not teamscope.allows(doc.team):
            raise StarletteHTTPException(status_code=404)
        return RedirectResponse(href(doc.parts), status_code=307)

    @router.get("/view/{path:path}")
    def view(request: Request, session: SessionDep, path: str, ansicht: str = "") -> Response:
        parts = ctx.locate(path)
        entry = found(parts)
        if entry.is_dir:
            shared = frame(parts)
            children = store.children(parts)
            shown = [c for c in children if c.rel.casefold() not in shared["hidden"]]
            effective = ctx.docs.folder_settings(parts)
            own_settings = ctx.docs.own_folder_settings(parts)
            return ctx.render(
                request,
                "folder.html",
                session,
                entry=entry,
                children=shown,
                archived_here=len(children) - len(shown),
                templates=store.templates(parts[0]),
                own_settings=own_settings,
                settings_form=edits.marked(folder_values(own_settings)),
                effective=effective,
                may_lead=session.user.leads(parts[0]),
                states={doc.path.lower(): doc for doc in ctx.docs.of_team(parts[0])},
                today=ctx.today(),
                **shared,
            )
        if not entry.is_markdown:
            shared = frame(parts)
            word, word_problem = None, ""
            if entry.name.lower().endswith(WORD_SUFFIX):
                try:
                    word = ctx.word.view_keyed(
                        store.file_key(parts), lambda: store.local_file(parts)
                    )
                except (WordError, NotFoundError) as exc:
                    word_problem = str(exc)
            # Ein PDF zeigt der Browser im Rahmen; „Text“ ist, was Suche und Prüfung sehen.
            doc: Doc | None = shared["doc"]
            shown = doc if doc is not None and entry.name.lower().endswith(PDF_SUFFIX) else None
            return ctx.render(
                request,
                "file.html",
                session,
                entry=entry,
                image_text=ctx.images.get(entry.rel) if entry.is_image else None,
                word=word,
                word_problem=word_problem,
                pdf=shown is not None,
                pdf_show="text" if ansicht == "text" else "pdf",
                pdf_text=ctx.docs.text_of(shown) if shown is not None else None,
                pdf_scan=ctx.docs.scan_of(shown) if shown is not None else None,
                narrow_chars=NARROW_TEXT_CHARS,
                **shared,
                **care_of(session, shared["doc"]),
            )
        try:
            document = store.read(parts)
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None
        except StoreError as exc:
            return ctx.render(
                request, "file.html", session, entry=entry, problem=str(exc), **frame(parts)
            )
        names = RefNames(ctx.database, ctx.allowed(session))
        refs = references(document.text)
        known = names.lookup(refs)
        versions = store.versions(parts)
        return ctx.render(
            request,
            "document.html",
            session,
            entry=entry,
            document=document,
            body=render(
                document.text,
                known,
                link=resolver(store, parts[:-1], "view"),
                image=resolver(store, parts[:-1], "raw"),
            ),
            refs=[(ref, known[ref]) for ref in refs if ref in known],
            versions=versions,
            outside=bool(versions) and store.changed_outside(parts, document),
            location=store.location(parts),
            versions_label=store.versions_label(parts),
            **(shared := frame(parts)),
            **care_of(session, shared["doc"]),
        )

    def deliver(
        parts: tuple[str, ...],
        entry: Entry,
        disposition: str,
        media_type: str | None = None,
        extra: dict[str, str] | None = None,
    ) -> Response:
        """Die Datei als Antwort: vom lokalen Pfad oder, über SMB, als Strom."""
        try:
            file = store.local_path(parts)
            if file is not None:
                return FileResponse(
                    file,
                    filename=entry.name,
                    content_disposition_type=disposition,
                    media_type=media_type,
                    headers=extra,
                )
            # Über SMB: als Strom, die Datei bleibt bis zum letzten Block offen.
            stack = contextlib.ExitStack()
            handle = stack.enter_context(store.open_file(parts))
        except (NotFoundError, OSError):
            raise StarletteHTTPException(status_code=404) from None

        def chunks() -> Iterator[bytes]:
            with stack:
                while block := handle.read(256 * 1024):
                    yield block

        return StreamingResponse(
            chunks(),
            media_type=media_type
            or mimetypes.guess_type(entry.name)[0]
            or "application/octet-stream",
            headers={
                "Content-Disposition": content_disposition(disposition, entry.name),
                "Content-Length": str(entry.size),
                **(extra or {}),
            },
        )

    @router.get("/raw/{path:path}")
    def raw(session: SessionDep, path: str) -> Response:
        parts = ctx.locate(path)
        entry = found(parts)
        # Nur Bilder zeigt der Browser direkt; alles andere lädt er herunter.
        return deliver(parts, entry, "inline" if entry.is_image else "attachment")

    @router.get("/pdf/{path:path}")
    def pdf(session: SessionDep, path: str) -> Response:
        """Ein PDF zum Anzeigen im Rahmen der Dokumentseite.
        Die einzige Antwort des Portals, die sich einbetten lässt, und nur in eine eigene Seite
        (``PDF_HEADERS``). Rechte wie beim Herunterladen; geliefert wird nur, was auf ``.pdf``
        endet und mit ``%PDF-`` beginnt, immer als ``application/pdf``."""
        parts = ctx.locate(path)
        entry = found(parts)
        if entry.is_dir or not entry.name.lower().endswith(PDF_SUFFIX):
            raise StarletteHTTPException(status_code=404)
        try:
            with store.open_file(parts) as handle:
                start = handle.read(len(PDF_MAGIC))
        except (NotFoundError, OSError):
            raise StarletteHTTPException(status_code=404) from None
        if start != PDF_MAGIC:
            raise StarletteHTTPException(status_code=404)
        return deliver(parts, entry, "inline", "application/pdf", PDF_HEADERS)

    @router.get("/history/{path:path}")
    def history(request: Request, session: SessionDep, path: str, v: str = "") -> Response:
        parts = ctx.locate(path)
        entry = found(parts)
        if not entry.is_markdown:
            raise StarletteHTTPException(status_code=404)
        try:
            document = store.read(parts)
        except StoreError:
            raise StarletteHTTPException(status_code=404) from None
        versions = store.versions(parts)
        outside = store.changed_outside(parts, document)
        if not v:
            return ctx.render(
                request,
                "history.html",
                session,
                entry=entry,
                document=document,
                versions=versions,
                outside=outside,
                versions_label=store.versions_label(parts),
                **(shared := frame(parts)),
                comments=ctx.docs.comments(shared["doc"].id) if shared["doc"] else {},
            )
        index = next((i for i, version in enumerate(versions) if version.name == v), None)
        if index is None:
            raise StarletteHTTPException(status_code=404)
        try:
            text = store.version_text(parts, v)
            older = (
                store.version_text(parts, versions[index + 1].name)
                if index + 1 < len(versions)
                else ""
            )
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None
        return ctx.render(
            request,
            "version.html",
            session,
            entry=entry,
            version=versions[index],
            previous=versions[index + 1] if index + 1 < len(versions) else None,
            lines=diff(older, text),
            is_current=index == 0 and not outside,
            **frame(parts),
        )

    return router
