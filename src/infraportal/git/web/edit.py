"""Git: Textdateien im Browser bearbeiten und neu anlegen (seit 3.56.0).

Nur auf main und nur für UTF-8-Text bis 512 KiB. Zeilenenden und ein BOM der bisherigen Datei
bleiben erhalten; der Browser schickt den Text immer mit CRLF. Scheitert das Speichern (neuerer
Stand, fehlender Kommentar), kommt die Seite mit dem eingegebenen Text zurück, statt ihn zu
verwerfen.

Seit 3.64.0 prüft das Speichern YAML, PowerShell, JSON, XML, TOML, INI und Shell auf Syntaxfehler
(git/syntax.py). Findet es einen, kommt die Seite mit den Fehlern zurück; „Trotzdem speichern“
(Feld ``force``) speichert ohne Prüfung. Der Editor im Browser fragt dieselbe Prüfung über
``/r/<Name>/check`` ab, während getippt wird.

Seit 3.65.0:

- Neue PowerShell-Dateien bekommen UTF-8 mit BOM und CRLF, neue Batch-Dateien CRLF. Windows
  PowerShell 5.1 liest eine Datei ohne BOM als ANSI; Umlaute werden dann zu Zeichensalat.
  Bestehenden PowerShell-Dateien ohne BOM bietet die Seite an, ihn zu ergänzen (Feld ``bom``).
- Speichern und die Prüfung im Editor warnen vor Zugangsdaten im Klartext (git/credentials.py);
  „Trotzdem speichern“ übergeht beide Warnungen.
- ``/r/<Name>/preview`` liefert den Zeilenvergleich gegen den gespeicherten Stand.
- Das Feld ``draft`` trägt die Kennung des Entwurfs im Browser; nach dem Speichern kommt sie als
  ``saved`` in der Adresse zurück, damit die Dateiseite genau diesen Entwurf löscht.
"""

from __future__ import annotations

import codecs
import re
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...repository import Session
from ...security import tokens_equal
from ...ui.kit import SessionDep
from ..credentials import Finding, scan
from ..lint import lint
from ..repository import RepoRow
from ..store import (
    MAX_DEPTH,
    MAX_TEXT_BYTES,
    ConflictError,
    NotFoundError,
    StoreError,
    UnchangedError,
    check_part,
    line_diff,
)
from ..syntax import Result, check, editor_languages, language_for
from .common import MAX_COMMENT, href
from .context import GitContext

FIELDS = (
    "csrf_token", "content", "comment", "expected", "filename", "folder", "force", "bom", "draft",
    "lint",
)  # fmt: skip
_DRAFT = re.compile(r"[A-Za-z0-9_-]{8,40}")


def editable(data: bytes) -> str | None:
    """Der Text zum Bearbeiten; None bei Binärdatei, anderer Kodierung oder zu groß."""
    if len(data) > MAX_TEXT_BYTES or b"\x00" in data[:8000]:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _key(name: str) -> str:
    language = language_for(name)
    return language.key if language else ""


def new_file_format(name: str) -> tuple[bool, bool]:
    """(BOM, CRLF) für eine neue Datei: PowerShell UTF-8 mit BOM und CRLF, Batch CRLF ohne BOM
    (cmd.exe liest einen BOM als Zeichen), alles andere LF ohne BOM."""
    key = _key(name)
    return key == "powershell", key in ("powershell", "batch")


def bom_offer(name: str, original: bytes) -> bool | None:
    """Ob die Seite anbietet, einer PowerShell-Datei den BOM zu ergänzen: None, wenn nicht
    (andere Sprache, BOM schon da, Skript mit ``#!`` für Linux); sonst die Vorgabe des Häkchens:
    gesetzt, wenn die Datei Zeichen außerhalb von ASCII enthält."""
    if _key(name) != "powershell" or original.startswith((codecs.BOM_UTF8, b"#!")):
        return None
    return not original.isascii()


def describe(data: bytes) -> str:
    """Kodierung und Zeilenenden einer Datei für den Hinweis unter dem Editor."""
    bom = "UTF-8 mit BOM" if data.startswith(codecs.BOM_UTF8) else "UTF-8 ohne BOM"
    if b"\r\n" in data:
        ends = "CRLF"
    elif b"\n" in data:
        ends = "LF"
    else:
        ends = "eine Zeile"
    return f"{bom}, {ends}"


def to_bytes(text: str, original: bytes | None, *, name: str = "", add_bom: bool = False) -> bytes:
    """Der Text aus dem Formular als Datei. Bestehende Datei: Zeilenenden und BOM wie bisher,
    ``add_bom`` ergänzt ihn. Neue Datei: nach :func:`new_file_format`, nie ein BOM vor ``#!``."""
    body = text.replace("\r\n", "\n").replace("\r", "\n")
    if original is not None:
        bom = original.startswith(codecs.BOM_UTF8) or add_bom
        crlf = b"\r\n" in original
    else:
        bom, crlf = new_file_format(name)
        bom = bom and not body.startswith("#!")
    if crlf:
        body = body.replace("\n", "\r\n")
    data = body.encode("utf-8")
    return codecs.BOM_UTF8 + data if bom else data


def _saved(target: str, draft: str) -> str:
    """Die Weiterleitung nach dem Speichern, mit der Kennung des Entwurfs im Browser."""
    return f"{target}&saved={quote(draft)}" if _DRAFT.fullmatch(draft) else target


def _comment(raw: str) -> str:
    return " ".join(raw.split())[:MAX_COMMENT]


def create_router(ctx: GitContext) -> APIRouter:
    router = APIRouter()
    store = ctx.store

    def allowed(request: Request, session: Session, repo: RepoRow) -> dict[str, object]:
        context = ctx.repo_context(request, session, repo)
        if not context["may_write"]:
            raise StarletteHTTPException(status_code=403)
        return context

    async def fields(request: Request, session: Session) -> dict[str, str]:
        # Eigenes Lesen statt posted(): Der Text darf größer sein als dessen Vorgabe für Felder.
        async with request.form(
            max_files=0, max_fields=len(FIELDS) + 2, max_part_size=3 * MAX_TEXT_BYTES
        ) as form:
            token = form.get("csrf_token")
            if not tokens_equal(token if isinstance(token, str) else "", session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            found = {name: form.get(name) for name in FIELDS}
        return {name: value if isinstance(value, str) else "" for name, value in found.items()}

    def page(
        request: Request,
        session: Session,
        repo: RepoRow,
        context: dict[str, object],
        *,
        parts: tuple[str, ...],
        content: str,
        expected: str,
        error: str = "",
        comment: str = "",
        new: bool = False,
        filename: str = "",
        problems: Result | None = None,
        secrets: list[Finding] | None = None,
        original: bytes | None = None,
        bom: bool | None = None,
        draft: str = "",
    ) -> Response:
        """Die Seite des Editors. ``original``: die gespeicherte Datei (Bearbeiten); ``bom``:
        die Wahl aus dem Formular, None beim ersten Aufruf; ``draft``: Kennung des Entwurfs."""
        path = filename if new else "/".join(parts)
        language = language_for(path)
        offer = bom_offer(path, original) if original is not None else None
        returned = bool(error or problems or secrets or draft)
        return ctx.render(
            request,
            "edit.html",
            session,
            status_code=409 if error or problems or secrets else 200,
            **context,
            secrets=secrets or [],
            file_format=describe(original) if original is not None else "",
            bom_offer=offer is not None,
            bom_checked=(offer if bom is None else bom) if offer is not None else False,
            draft=draft if _DRAFT.fullmatch(draft) else "",
            returned=returned,
            preview_href=href(repo, "preview"),
            parts=parts,
            content=content,
            expected=expected,
            error=error,
            comment=comment,
            new=new,
            filename=filename,
            max_kib=MAX_TEXT_BYTES // 1024,
            problems=problems,
            language=language,
            languages=editor_languages(),
            check_href=href(repo, "check"),
        )

    @router.get("/r/{name}/edit/{path:path}", response_class=HTMLResponse)
    def edit_form(request: Request, session: SessionDep, name: str, path: str) -> Response:
        repo = ctx.load(name)
        context = allowed(request, session, repo)
        parts = ctx.locate(path)
        try:
            data = store.read(repo.id, parts)
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None
        text = editable(data.data)
        if text is None:
            return RedirectResponse(href(repo, "blob", parts) + "?msg=edit-binary", 303)
        return page(
            request, session, repo, context, parts=parts, content=text,
            expected=store.head(repo.id) or "", original=data.data,
        )  # fmt: skip

    def warnings(path: str, values: dict[str, str]) -> tuple[Result | None, list[Finding]]:
        """Syntaxfehler und mögliche Zugangsdaten; beides leer bei „Trotzdem speichern“."""
        if values["force"]:
            return None, []
        found = check(path, values["content"])
        return (found if found is not None and found.problems else None), scan(values["content"])

    @router.post("/r/{name}/edit/{path:path}", response_class=HTMLResponse)
    async def edit_save(request: Request, session: SessionDep, name: str, path: str) -> Response:
        values = await fields(request, session)

        def handle() -> Response:
            repo = ctx.load(name)
            context = allowed(request, session, repo)
            parts = ctx.locate(path)
            comment = _comment(values["comment"])
            try:
                original: bytes | None = store.read(repo.id, parts).data
            except NotFoundError:
                original = None

            def again(
                error: str = "",
                problems: Result | None = None,
                secrets: list[Finding] | None = None,
            ) -> Response:
                return page(
                    request, session, repo, context, parts=parts, content=values["content"],
                    expected=values["expected"], error=error, comment=comment, problems=problems,
                    secrets=secrets, original=original, bom=values["bom"] == "1",
                    draft=values["draft"],
                )  # fmt: skip

            if original is None:
                return again("Die Datei gibt es im aktuellen Stand nicht mehr.")
            add_bom = values["bom"] == "1" and bom_offer("/".join(parts), original) is not None
            data = to_bytes(values["content"], original, add_bom=add_bom)
            if len(data) > MAX_TEXT_BYTES:
                return again(f"Der Text ist größer als {MAX_TEXT_BYTES // 1024} KiB.")
            if not comment:
                return again("Der Kommentar zum Stand fehlt.")
            problems, secrets = warnings("/".join(parts), values)
            if problems is not None or secrets:
                return again(problems=problems, secrets=secrets)
            try:
                ctx.save(
                    request, session, repo, [(parts, data)], comment,
                    values["expected"] or None, "Git: Datei bearbeiten",
                )  # fmt: skip
            except ConflictError:
                return again(
                    "Nicht gespeichert: Inzwischen gibt es einen neueren Stand. Dein Text steht "
                    "noch hier; sichere ihn, lade die Datei neu und übertrage die Änderung."
                )
            except UnchangedError:
                target = href(repo, "blob", parts) + "?msg=same"
                return RedirectResponse(_saved(target, values["draft"]), 303)
            target = href(repo, "blob", parts) + "?msg=edited"
            return RedirectResponse(_saved(target, values["draft"]), 303)

        return await run_in_threadpool(handle)

    @router.get("/r/{name}/new", response_class=HTMLResponse)
    def new_form(request: Request, session: SessionDep, name: str) -> Response:
        repo = ctx.load(name)
        context = allowed(request, session, repo)
        folder = ctx.locate(request.query_params.get("in", ""))
        return page(
            request, session, repo, context, parts=folder, content="",
            expected=store.head(repo.id) or "", new=True,
        )  # fmt: skip

    @router.post("/r/{name}/new", response_class=HTMLResponse)
    async def new_save(request: Request, session: SessionDep, name: str) -> Response:
        values = await fields(request, session)

        def handle() -> Response:
            repo = ctx.load(name)
            context = allowed(request, session, repo)
            comment = _comment(values["comment"])
            raw_name = values["filename"].strip()

            def again(
                error: str,
                folder: tuple[str, ...] = (),
                problems: Result | None = None,
                secrets: list[Finding] | None = None,
            ) -> Response:
                return page(
                    request, session, repo, context, parts=folder, content=values["content"],
                    expected=values["expected"], error=error, comment=comment, new=True,
                    filename=raw_name, problems=problems, secrets=secrets, draft=values["draft"],
                )  # fmt: skip

            try:
                folder = tuple(
                    check_part(part)
                    for part in values["folder"].replace("\\", "/").split("/")
                    if part
                )
                given = [part for part in raw_name.replace("\\", "/").split("/") if part]
                if not given:
                    return again("Der Dateiname fehlt.")
                parts = (*folder, *(check_part(part) for part in given))
            except ValueError as exc:
                return again(f"Unerlaubter Name: {exc}")
            if len(parts) > MAX_DEPTH:
                return again("Die Ordner sind zu tief verschachtelt.", folder)
            data = to_bytes(values["content"], None, name=parts[-1])
            if len(data) > MAX_TEXT_BYTES:
                return again(f"Der Text ist größer als {MAX_TEXT_BYTES // 1024} KiB.", folder)
            if not comment:
                return again("Der Kommentar zum Stand fehlt.", folder)
            try:
                store.read(repo.id, parts)
            except NotFoundError:
                pass
            else:
                return again("Eine Datei dieses Namens gibt es schon.", folder)
            try:
                if store.is_dir(repo.id, parts):
                    return again("Einen Ordner dieses Namens gibt es schon.", folder)
            except NotFoundError:
                pass
            problems, secrets = warnings(parts[-1], values)
            if problems is not None or secrets:
                return again("", folder, problems, secrets)
            try:
                ctx.save(
                    request, session, repo, [(parts, data)], comment,
                    values["expected"] or None, "Git: Datei anlegen",
                )  # fmt: skip
            except ConflictError:
                return again(
                    "Nicht gespeichert: Inzwischen gibt es einen neueren Stand. Dein Text steht "
                    "noch hier; lade die Seite neu und lege die Datei erneut an.",
                    folder,
                )
            except StoreError:
                return again("Die Datei ließ sich so nicht anlegen.", folder)
            target = href(repo, "blob", parts) + "?msg=created-file"
            return RedirectResponse(_saved(target, values["draft"]), 303)

        return await run_in_threadpool(handle)

    @router.post("/r/{name}/check")
    async def syntax_check(request: Request, session: SessionDep, name: str) -> Response:
        """Prüfung für den Editor als JSON, nichts wird gespeichert: Syntax je nach Sprache,
        dazu für jede Datei ``secrets`` (mögliche Zugangsdaten, nur Zeile und Art). Mit
        ``lint=1`` stattdessen die Hinweise des Linters (seit 3.69.0)."""
        values = await fields(request, session)

        def handle() -> Response:
            allowed(request, session, ctx.load(name))
            if len(values["content"].encode("utf-8")) > MAX_TEXT_BYTES:
                return JSONResponse(
                    {"available": False, "note": "Text zu groß", "problems": [], "secrets": []}
                )
            if values["lint"] == "1":
                # Seit 3.69.0: Hinweise von PSScriptAnalyzer bzw. pyflakes, eigene, seltenere
                # Abfrage.
                hints = lint(values["filename"], values["content"])
                return JSONResponse(
                    hints.as_dict()
                    if hints is not None
                    else {"tool": "", "available": False, "note": "", "hints": []}
                )
            result = check(values["filename"], values["content"])
            answer = (
                result.as_dict()
                if result is not None
                else {"available": False, "note": "", "problems": []}
            )
            answer["secrets"] = [found.as_dict() for found in scan(values["content"])]
            return JSONResponse(answer)

        return await run_in_threadpool(handle)

    @router.post("/r/{name}/preview")
    async def preview(request: Request, session: SessionDep, name: str) -> Response:
        """Zeilenvergleich des Editor-Texts gegen die gespeicherte Datei, als JSON. ``filename``
        ist der Pfad der Datei; gibt es sie nicht, ist alles neu."""
        values = await fields(request, session)

        def handle() -> Response:
            repo = ctx.load(name)
            allowed(request, session, repo)
            text = values["content"]
            if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
                return JSONResponse(
                    {"lines": [], "note": "Der Text ist zu groß für einen Vergleich."}
                )
            original: bytes | None = None
            parts: tuple[str, ...] = ()
            try:
                parts = ctx.locate(values["filename"]) if values["filename"].strip("/") else ()
                if parts:
                    original = store.read(repo.id, parts).data
            except (NotFoundError, StoreError, StarletteHTTPException):
                original = None
            before = editable(original) if original is not None else ""
            if before is None:
                return JSONResponse({"lines": [], "note": "Die gespeicherte Datei ist kein Text."})
            lines = line_diff(before, text)
            if original is None:
                bom, crlf = new_file_format(values["filename"])
                bom = bom and not text.startswith("#!")
                fmt = f"UTF-8 {'mit' if bom else 'ohne'} BOM, {'CRLF' if crlf else 'LF'}"
                note = f"Neue Datei. Gespeichert als {fmt}."
            else:
                note = f"Gespeichert als {describe(original)} wie bisher."
                if values["bom"] == "1" and bom_offer("/".join(parts), original) is not None:
                    note = f"Gespeichert mit BOM; bisher {describe(original)}."
                if not lines:
                    note = "Keine Änderung gegenüber dem gespeicherten Stand. " + note
            return JSONResponse(
                {
                    "lines": [list(line) for line in lines],
                    "added": sum(1 for sign, _ in lines if sign == "+"),
                    "removed": sum(1 for sign, _ in lines if sign == "-"),
                    "note": note,
                }
            )

        return await run_in_threadpool(handle)

    return router
