"""Dokumentation: Dokument anlegen, bearbeiten, früheren Stand zurückholen; Vorschläge für
``#``-Verweise."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import APIRouter, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from starlette.background import BackgroundTask
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...db import utc_now
from ...tasklinks import RefNames, ref_from
from ...team_term import TERM
from ...ui.kit import SessionDep, posted, require_write
from ..codelinks import new_file_refs
from ..gaps import SERVER_REF, SYSTEM_REF
from ..markdown import references, render
from ..notify import KIND_CHANGE_REQUEST, KIND_CHANGED, Notice
from ..repository import STATUS_DRAFT, Doc
from ..store import MARKDOWN_SUFFIX, ConflictError, Node, NotFoundError, StoreError, check_name
from .common import MAX_COMMENT, PREFIX, href, resolver
from .context import DocsContext


@dataclass(frozen=True)
class NewRef:
    """Verweis, mit dem ein neues Dokument beginnt (Doku-Lücken der Pflegeliste)."""

    text: str
    """Wie im Text, ohne ``#``: ``systems/12``."""
    label: str
    name: str


def approval_rule(ctx: DocsContext) -> Callable[[tuple[str, ...], SessionDep], bool]:
    """Gibt in diesem Ordner die Leitung frei, und ist dieser Benutzer nicht die Leitung?"""

    def needs_approval(parts: tuple[str, ...], session: SessionDep) -> bool:
        return bool(ctx.docs.folder_settings(parts[:-1]).approval) and not session.user.leads(
            parts[0]
        )

    return needs_approval


def create_router(ctx: DocsContext) -> APIRouter:
    router = APIRouter()
    store = ctx.store

    def folders() -> list[str]:
        """Alle Ordner, die dieser Benutzer sieht, für die Auswahl beim Anlegen."""
        found: list[str] = []

        def walk(nodes: tuple[Node, ...]) -> None:
            for node in nodes:
                if node.entry.is_dir:
                    found.append(node.entry.rel)
                    walk(node.children)

        for team in ctx.teams():
            found.append(team)
            walk(store.tree(team)[0])
        return found

    def templates() -> list[tuple[str, str]]:
        """(Pfad, Anzeige) aller Vorlagen der Sachgebiete, die dieser Benutzer sieht."""
        return [
            (item.rel, f"{team}: {item.title}")
            for team in ctx.teams()
            for item in store.templates(team)
        ]

    def named_ref(raw: str, session: SessionDep) -> NewRef | None:
        """Der Server zum Verweis; None, wenn es ihn für diesen Benutzer nicht gibt."""
        ref = ref_from(raw)
        if ref is None or ref.prefix not in (SYSTEM_REF, SERVER_REF):
            return None
        target = RefNames(ctx.database, ctx.allowed(session)).lookup([ref]).get(ref)
        return target and NewRef(f"{ref.prefix}/{ref.id}", target.label, target.name)

    def from_template(
        folder: tuple[str, ...], chosen: str, name: str, session: SessionDep
    ) -> str | None:
        """Text des neuen Dokuments: aus der gewählten Vorlage, sonst aus der des Ordners.

        ``chosen`` ist leer (Vorgabe des Ordners), ``-`` (ohne Vorlage) oder der Pfad einer
        Vorlage desselben Sachgebiets."""
        if chosen == "-":
            return None
        known = {item.rel for item in store.templates(folder[0])}
        if chosen and chosen not in known:
            raise StoreError(f"Die Vorlage gehört nicht zum {TERM.one} dieses Ordners.")
        rel = chosen or ctx.docs.folder_settings(folder).template
        if not rel or rel not in known:
            return None
        text = store.read(tuple(rel.split("/"))).text
        values = {
            "Titel": name[: -len(MARKDOWN_SUFFIX)],
            "Datum": ctx.today().strftime("%d.%m.%Y"),
            "Benutzer": session.user.label,
        }
        for key, value in values.items():
            text = text.replace("{{" + key + "}}", value)
        return text

    needs_approval = approval_rule(ctx)

    def markdown(path: str) -> tuple[str, ...]:
        parts = ctx.locate(path)
        if len(parts) < 2 or not parts[-1].lower().endswith(".md"):
            raise StarletteHTTPException(status_code=404)
        return parts

    def unseen_files(parts: tuple[str, ...], text: str, session: SessionDep) -> str:
        """Warum der Text nicht gespeichert wird: Er verweist neu auf eine Datei im Git, die der
        Benutzer nicht öffnen darf oder die es nicht gibt (beides klingt gleich). Leer, wenn
        nichts dagegen spricht. Bestehende Verweise anderer bleiben beim Bearbeiten erlaubt."""
        try:
            before = store.read(parts).text
        except StoreError:
            before = ""
        wanted = new_file_refs(text, before)
        known = RefNames(ctx.database, ctx.allowed(session)).lookup(wanted) if wanted else {}
        missing = [ref.token for ref in wanted if ref not in known]
        if not missing:
            return ""
        return (
            f"Nicht gespeichert: {', '.join(missing[:5])} gibt es nicht, oder dir fehlt der"
            " Zugriff. Auf eine Datei im Git verweist nur, wer sie öffnen darf."
        )

    def changed_notice(session: SessionDep, doc: Doc | None, comment: str) -> BackgroundTask | None:
        """Nachricht an alle, die das Dokument beobachten, außer an den, der gespeichert hat."""
        if doc is None:
            return None
        watchers = [uid for uid in ctx.flow.watcher_ids(doc.id) if uid != session.user.id]
        return ctx.announce(
            watchers,
            Notice(
                KIND_CHANGED,
                ctx.today().isoformat(),
                f"Dokument geändert: {doc.title}",
                f"{session.user.label} hat ein Dokument geändert, das du beobachtest.",
                comment or doc.title,
                f"{PREFIX}/{doc.id}",
            ),
        )

    def propose(
        request: Request,
        session: SessionDep,
        parts: tuple[str, ...],
        text: str,
        digest: str,
        comment: str,
    ) -> Response:
        """Statt zu speichern: den Text als Änderungsantrag ablegen."""
        try:
            current = store.read(parts)
        except StoreError:
            raise StarletteHTTPException(status_code=404) from None
        ctx.sync(parts[0], force=True)
        doc = ctx.docs.by_path("/".join(parts))
        if doc is None:
            raise StarletteHTTPException(status_code=404)
        body = "\n".join(text.replace("\r\n", "\n").replace("\r", "\n").rstrip().split("\n")) + "\n"
        if body == current.text.replace("\r\n", "\n"):
            return RedirectResponse(href(parts) + "?msg=same", status_code=303)
        change_id = ctx.flow.propose(
            doc.id, session.user.username, session.user.id, digest, body, comment, utc_now()
        )
        ctx.note(request, session, "Änderungsantrag stellen", "/".join(parts))
        leads = [uid for uid in ctx.docs.lead_ids(doc.team) if uid != session.user.id]
        task = ctx.announce(
            leads,
            Notice(
                KIND_CHANGE_REQUEST,
                ctx.today().isoformat(),
                f"Änderungsantrag: {doc.title}",
                f"{session.user.label} schlägt eine Änderung vor. Die Leitung gibt sie frei.",
                comment or doc.title,
                f"{PREFIX}/change/{change_id}",
            ),
        )
        return RedirectResponse(href(parts) + "?msg=proposed", status_code=303, background=task)

    @router.get("/new")
    def new_form(
        request: Request,
        session: SessionDep,
        folder: str = Query("", alias="in"),
        name: str = "",
        verweis: str = "",
    ) -> Response:
        """``name`` und ``verweis`` belegen das Formular vor (Doku-Lücken der Pflegeliste)."""
        require_write(request)
        chosen = "/".join(ctx.locate(folder)) if folder else ""
        return ctx.render(
            request,
            "new.html",
            session,
            folders=folders(),
            folder=chosen,
            doc_name=" ".join(name.split())[:120],
            problem="",
            templates=templates(),
            template="",
            ref=named_ref(verweis, session),
        )

    @router.post("/new")
    async def new(request: Request, session: SessionDep) -> Response:
        require_write(request)
        fields = await posted(request, session, "folder", "name", "template", "ref", max_fields=6)

        def handle() -> Response:
            folder = ctx.locate(fields["folder"])
            ref = named_ref(fields["ref"], session)
            try:
                name = check_name(fields["name"])
                text = from_template(folder, fields["template"], name, session)
                if ref is not None:
                    start = text or f"# {name.removesuffix(MARKDOWN_SUFFIX)}\n"
                    text = f"{start.rstrip()}\n\n{ref.label}: #{ref.text}\n"
                parts = store.create(folder, name, session.user.username, text)
            except NotFoundError:
                raise StarletteHTTPException(status_code=404) from None
            except StoreError as exc:
                return ctx.render(
                    request,
                    "new.html",
                    session,
                    status_code=422,
                    folders=folders(),
                    folder="/".join(folder),
                    doc_name=fields["name"],
                    problem=str(exc),
                    templates=templates(),
                    template=fields["template"],
                    ref=ref,
                )
            doc = ctx.record(session.user.username, parts, "angelegt")
            if doc is not None:
                # Wer anlegt, ist zuständig, bis jemand anderes eingetragen wird; so steht
                # kein neues Dokument unter „noch zuzuordnen“.
                today = ctx.today()
                ctx.review.assign(
                    [doc.id],
                    session.user.id,
                    ctx.review.proposal(folder, today),
                    by=session.user.username,
                    today=today,
                    now=utc_now(),
                )
                ctx.docs.set_status(doc.id, STATUS_DRAFT, utc_now())
            ctx.note(request, session, "Dokument anlegen", "/".join(parts))
            return RedirectResponse(href(parts, "edit") + "?msg=added", status_code=303)

        return await run_in_threadpool(handle)

    @router.get("/edit/{path:path}")
    def edit_form(request: Request, session: SessionDep, path: str) -> Response:
        require_write(request)
        parts = markdown(path)
        try:
            document = store.read(parts)
        except StoreError:
            raise StarletteHTTPException(status_code=404) from None
        return ctx.render(
            request,
            "edit.html",
            session,
            rel="/".join(parts),
            doc_name=parts[-1],
            text=document.text,
            digest=document.digest,
            problem="",
            approval=needs_approval(parts, session),
        )

    @router.post("/edit/{path:path}")
    async def edit(request: Request, session: SessionDep, path: str) -> Response:
        require_write(request)
        fields = await posted(request, session, "text", "digest", "comment", "action", max_fields=6)

        def handle() -> Response:
            parts = markdown(path)
            comment = " ".join(fields["comment"].split())[:MAX_COMMENT]
            if fields["action"] == "preview":
                # Nichts wird gespeichert: Der Text kommt gerendert unter das Formular zurück.
                names = RefNames(ctx.database, ctx.allowed(session))
                return ctx.render(
                    request,
                    "edit.html",
                    session,
                    rel="/".join(parts),
                    doc_name=parts[-1],
                    text=fields["text"],
                    digest=fields["digest"],
                    problem="",
                    comment=comment,
                    approval=needs_approval(parts, session),
                    preview=render(
                        fields["text"],
                        names.lookup(references(fields["text"])),
                        link=resolver(store, parts[:-1], "view"),
                        image=resolver(store, parts[:-1], "raw"),
                    ),
                )
            refused = unseen_files(parts, fields["text"], session)
            if refused:
                return ctx.render(
                    request,
                    "edit.html",
                    session,
                    status_code=422,
                    rel="/".join(parts),
                    doc_name=parts[-1],
                    text=fields["text"],
                    digest=fields["digest"],
                    problem=refused,
                    comment=comment,
                    approval=needs_approval(parts, session),
                )
            if needs_approval(parts, session):
                return propose(request, session, parts, fields["text"], fields["digest"], comment)
            try:
                changed = store.save(
                    parts, fields["text"], session.user.username, expected=fields["digest"]
                )
            except ConflictError as exc:
                try:
                    digest = store.read(parts).digest
                except StoreError:
                    raise StarletteHTTPException(status_code=404) from None
                # Der eigene Text bleibt im Formular; ein zweites Speichern überschreibt bewusst.
                return ctx.render(
                    request,
                    "edit.html",
                    session,
                    status_code=409,
                    rel="/".join(parts),
                    doc_name=parts[-1],
                    text=fields["text"],
                    digest=digest,
                    problem=str(exc),
                    conflict=True,
                )
            except NotFoundError:
                raise StarletteHTTPException(status_code=404) from None
            except StoreError as exc:
                return ctx.render(
                    request,
                    "edit.html",
                    session,
                    status_code=422,
                    rel="/".join(parts),
                    doc_name=parts[-1],
                    text=fields["text"],
                    digest=fields["digest"],
                    problem=str(exc),
                )
            task = None
            if changed:
                doc = ctx.record(session.user.username, parts, comment)
                ctx.note(request, session, "Dokument speichern", "/".join(parts))
                task = changed_notice(session, doc, comment)
            return RedirectResponse(
                href(parts) + ("?msg=saved" if changed else "?msg=same"),
                status_code=303,
                background=task,
            )

        return await run_in_threadpool(handle)

    @router.post("/restore/{path:path}")
    async def restore(request: Request, session: SessionDep, path: str) -> Response:
        require_write(request)
        fields = await posted(request, session, "version", max_fields=3)

        def handle() -> Response:
            parts = markdown(path)
            if needs_approval(parts, session):
                # Zurückholen ist eine Änderung ohne Antrag: nur die Leitung.
                raise StarletteHTTPException(status_code=403)
            try:
                text = store.version_text(parts, fields["version"])
                changed = store.save(parts, text, session.user.username)
            except NotFoundError:
                raise StarletteHTTPException(status_code=404) from None
            except StoreError:
                raise StarletteHTTPException(status_code=409) from None
            if changed:
                ctx.record(
                    session.user.username,
                    parts,
                    f"Stand von {fields['version'].split('_')[0]} wiederhergestellt",
                )
                ctx.note(
                    request,
                    session,
                    "Dokument zurücksetzen",
                    f"{'/'.join(parts)} auf {fields['version']}",
                )
            return RedirectResponse(
                href(parts) + ("?msg=restored" if changed else "?msg=same"), status_code=303
            )

        return await run_in_threadpool(handle)

    return router
