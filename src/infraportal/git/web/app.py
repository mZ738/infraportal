"""Git: Oberfläche im Browser. Hier: Aufbau, Liste und Anlegen; dazu, was Klonen und Pushen
(smarthttp.py) vom Portal brauchen: wer hinter einem Token steht und was nach einem Push
festzuhalten ist."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import Scope

from ... import teamscope
from ...audit import AuditLog
from ...audit import note as audit_note
from ...config import GIT_APP, TASKS_APP, Settings
from ...db import Database, utc_now
from ...followups import Followups
from ...repository import Session, User
from ...scope import SESSION_SCOPE_KEY
from ...security import LoginThrottle
from ...shared import keep
from ...suggestions import team_choices_for
from ...tasklinks import RefNames, parse
from ...team_term import TERM
from ...ui.kit import (
    SessionDep,
    can_write,
    install_error_page,
    install_security,
    make_templates,
    page_context,
    posted,
    sees,
)
from ..files import FileIndex
from ..notify import KIND_CHANGED, KIND_MERGE_REQUEST, Notice, Send, deliver
from ..repository import (
    MAX_DESCRIPTION,
    MR_OPEN,
    TOKEN_DAYS,
    VIA_GIT,
    VIA_PORTAL,
    GitRepository,
    RepoRow,
    check_name,
)
from ..smarthttp import Access, GitHttp, RefUpdate
from ..store import CommitInfo, NotFoundError, Store, StoreError, clean
from . import edit, mr, read, tokens, write
from .common import (
    FLASH,
    MAIN_REF,
    MAX_FOLDER_FILES,
    MAX_TEAM,
    PREFIX,
    ago,
    day_label,
    href,
    join,
    size,
)
from .context import GitContext
from .refs import Linker

logger = logging.getLogger("infraportal.git.web")
INDEX_LIMIT = 2000
"""Höchstens so viele Stände je Push oder Branch nach Verweisen durchsuchen."""

_PACKAGE_DIR = Path(__file__).parent.parent


def _scope_ip(scope: Scope) -> str:
    client = scope.get("client")
    return client[0] if client else "unbekannt"


def create_app(
    settings: Settings,
    database: Database,
    *,
    audit: AuditLog | None = None,
    send: Send | None = None,
    user_of: Callable[[int], User | None] | None = None,
    account_ok: Callable[[User], bool] | None = None,
    task_backlinks: Callable[..., object] | None = None,
    followups: Followups | None = None,
    files_changed: Callable[[], object] | None = None,
) -> FastAPI:
    """``send`` stellt einer Person eine Nachricht zu (nur mit Monitoring). ``user_of`` liefert
    den Benutzer zu einem Token, ``account_ok`` prüft ein AD-Konto nach; ohne ``user_of`` gibt
    es kein Klonen und Pushen (Tests einzelner Seiten). ``task_backlinks`` liefert den Reiter
    „Aufgaben“ (seit 3.56.0, tasklinks.Backlinks); ohne gibt es ihn nicht.
    ``files_changed`` wird gerufen, sobald sich Dateien auf main geändert haben (Dokumentation)."""
    store = Store(settings.database_path.parent / "git")
    repos = GitRepository(database)
    files = FileIndex(database, store)
    max_bytes = settings.git_max_push_mb * 1024 * 1024
    app = FastAPI(title="Git", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store
    app.state.repository = repos
    templates = make_templates(
        _PACKAGE_DIR,
        PREFIX,
        settings.display_timezone,
        database=database,
        team_choices=team_choices_for(database, settings.enabled_apps),
        task_backlinks=task_backlinks,
    )
    templates.env.filters["size"] = size
    templates.env.filters["ago"] = ago
    zone = settings.display_timezone
    templates.env.filters["day"] = lambda value: day_label(value, zone)
    templates.env.globals["path_of"] = join
    templates.env.globals["max_mb"] = settings.git_max_push_mb
    templates.env.globals["max_folder_files"] = MAX_FOLDER_FILES
    templates.env.globals["token_days"] = TOKEN_DAYS
    templates.env.globals["repo_href"] = href
    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")
    # Ein Formular trägt die Dateien eines Stands; dazu etwas Luft für die übrigen Felder.
    install_security(app, PREFIX, max_bytes + 1024 * 1024)
    install_error_page(app, templates)
    mail_host = urlsplit(settings.base_url or "").hostname or "portal.invalid"

    # --- Verweise in Kommentaren von Ständen (seit 3.57.0) ---------------------------------

    def index_commits(repo_id: int, commits: Sequence[CommitInfo]) -> None:
        """Hält die ``#``-Verweise der Stände fest (für „Weitere Einträge, die hierauf
        verweisen“). Nur ausgeschriebene Verweise: ``#12`` allein kann in einem gepushten Stand
        auch eine Nummer eines anderen Systems sein."""
        repos.index_commits(
            repo_id,
            [
                (info.id, info.summary, info.at, ref.prefix, ref.id)
                for info in commits
                for ref in parse(info.summary, info.body)
            ],
        )

    def index_range(repo_id: int, new: str, old: str | None) -> None:
        """Die Stände bis ``new``, die nicht schon in ``old`` sind. Ein Fehler hier hält keinen
        Push und kein Speichern auf; es fehlen dann nur Rückverweise."""
        try:
            commits, _ = store.log_range(repo_id, new, old or None, limit=INDEX_LIMIT)
            index_commits(repo_id, commits)
        except (StoreError, OSError, ValueError, KeyError):
            logger.warning("Git: Verweise der Stände nicht gelesen (Repository %s)", repo_id)

    def tell_files_changed() -> None:
        if files_changed is None:
            return
        try:
            files_changed()
        except Exception:  # der Stand ist gespeichert; der stündliche Lauf holt es nach
            logger.exception("Git: Geänderte Dateien nicht an die Dokumentation gemeldet")

    def index_files(repo_id: int) -> None:
        """Nach einem neuen Stand auf main: Nummern der Dateien nachziehen. Ein Fehler hier hält
        keinen Push und kein Speichern auf; der nächste Stand oder Start holt ihn nach."""
        try:
            changed = files.sync(repo_id, utc_now())
        except Exception:  # der Stand selbst ist gespeichert
            logger.exception("Git: Dateien nicht abgeglichen (Repository %s)", repo_id)
            return
        if changed:
            tell_files_changed()

    def index_all() -> None:
        """Beim Start (web/lifespan.py, nach der Migration) einmal je Repository den ganzen
        Verlauf aller Branches: Repositories von vor 3.57.0 und solche, die beim letzten Start
        nicht lesbar waren. Dazu die Dateien jedes Repositorys, dessen main weiter ist."""
        changed, failed = files.sync_all(utc_now())
        for repo_id in failed:
            logger.warning("Git: Dateien nicht abgeglichen (Repository %s)", repo_id)
        if changed:
            tell_files_changed()
        for repo_id in repos.unindexed_ids():
            try:
                for _, sha in store.branches(repo_id) if store.exists(repo_id) else []:
                    commits, _ = store.log_range(repo_id, sha, None, limit=INDEX_LIMIT)
                    index_commits(repo_id, commits)
            except (StoreError, OSError, ValueError, KeyError):
                logger.warning("Git: Verlauf von Repository %s nicht gelesen", repo_id)
                continue
            repos.mark_indexed(repo_id)

    app.state.index_commits = index_all

    def render(
        request: Request,
        name: str,
        session: Session | None,
        *,
        status_code: int = 200,
        **context: object,
    ) -> Response:
        return templates.TemplateResponse(
            request,
            name,
            {**page_context(request, session, FLASH), **context},
            status_code=status_code,
        )

    def note(request: Request, session: Session, action: str, target: str = "") -> None:
        logger.info("%s: %s von %s", action, target, session.user.username)
        audit_note(request, audit, session.user.username, action, target=target)

    def linker(request: Request) -> Linker:
        session = request.scope.get(SESSION_SCOPE_KEY)
        if session is None:
            return Linker(None)
        found = getattr(request.state, "git_linker", None)
        if isinstance(found, Linker):
            return found
        user = session.user
        made = Linker(
            RefNames(database, lambda app: settings.is_enabled(app) and user.can_use(app))
        )
        request.state.git_linker = made
        return made

    templates.env.globals["task_refs"] = lambda request, text: linker(request).html(text)

    def load(name: str) -> RepoRow:
        repo = repos.by_name(name.lower())
        if repo is None or not store.exists(repo.id):
            raise StarletteHTTPException(status_code=404)
        return repo

    def locate(raw: str) -> tuple[str, ...]:
        try:
            return clean(raw)
        except NotFoundError:
            raise StarletteHTTPException(status_code=404) from None

    def base_url(request: Request) -> str:
        return settings.base_url or str(request.base_url).rstrip("/")

    def repo_context(request: Request, session: Session, repo: RepoRow) -> dict[str, Any]:
        return {
            "repo": repo,
            "clone_url": f"{base_url(request)}{PREFIX}/{repo.name}.git",
            "may_write": can_write(request) and not repo.archived,
            "may_lead": can_write(request) and session.user.leads(repo.team),
            "may_remove": session.user.is_admin and repo.archived,
            "mr_open": repos.mr_counts(repo.id)[MR_OPEN],
            "tasks_tab": task_backlinks is not None and sees(request, TASKS_APP),
        }

    def author(user: User) -> str:
        label = "".join(ch for ch in user.label if ch not in "<>\r\n").strip() or "Portal"
        local = "".join(ch for ch in user.username if ch.isalnum() or ch in "._-") or "benutzer"
        return f"{label} <{local}@{mail_host}>"

    def zone_seconds(now: datetime) -> int:
        offset = now.astimezone(settings.display_timezone).utcoffset()
        return int(offset.total_seconds()) if offset else 0

    def announce(repo: RepoRow, actor_id: int, who: str, new: str, summary: str) -> None:
        """Nachricht an die Beobachter, außer an die Person selbst."""
        watchers = [user_id for user_id in repos.watcher_ids(repo.id) if user_id != actor_id]
        if not watchers or send is None:
            return
        now = utc_now()
        deliver(
            send,
            watchers,
            Notice(
                KIND_CHANGED,
                now.astimezone(settings.display_timezone).strftime("%Y-%m-%d"),
                f"Git: neuer Stand in {repo.name}",
                f"Im Repository {repo.name} ({repo.team}) gibt es einen neuen Stand.",
                f"{summary or 'ohne Kommentar'} ({who})",
                f"{PREFIX}/r/{repo.name}/commit/{new}",
            ),
        )

    def inform(repo: RepoRow, actor_id: int, title: str, line: str, link: str) -> None:
        watchers = [user_id for user_id in repos.watcher_ids(repo.id) if user_id != actor_id]
        if not watchers or send is None:
            return
        now = utc_now()
        deliver(
            send,
            watchers,
            Notice(
                KIND_MERGE_REQUEST,
                now.astimezone(settings.display_timezone).strftime("%Y-%m-%d"),
                title,
                f"Im Repository {repo.name} ({repo.team}):",
                line,
                link,
            ),
        )

    def merge(
        request: Request,
        session: Session,
        repo: RepoRow,
        source: str,
        message: str,
        expected: str,
    ) -> tuple[str, str]:
        now = utc_now()
        new, head = store.merge(
            repo.id,
            source,
            expected=expected,
            author=author(session.user),
            message=message,
            now=now,
            zone_seconds=zone_seconds(now),
        )
        repos.record_push(
            repo.id,
            session.user.username,
            VIA_PORTAL,
            MAIN_REF,
            expected,
            new,
            False,
            now,
            head=new,
        )
        index_range(repo.id, new, expected)
        index_files(repo.id)
        note(request, session, "Git: Merge Request mergen", f"{repo.name}: {source} → main")
        announce(repo, session.user.id, session.user.label, new, message.splitlines()[0])
        return new, head

    def save(
        request: Request,
        session: Session,
        repo: RepoRow,
        files: Sequence[tuple[tuple[str, ...], bytes | None]],
        comment: str,
        expected: str | None,
        action: str,
    ) -> str:
        now = utc_now()
        new = store.write(
            repo.id,
            files,
            author=author(session.user),
            message=comment,
            now=now,
            zone_seconds=zone_seconds(now),
            expected=expected,
        )
        repos.record_push(
            repo.id,
            session.user.username,
            VIA_PORTAL,
            MAIN_REF,
            expected or "",
            new,
            False,
            now,
            head=new,
        )
        index_range(repo.id, new, expected)
        index_files(repo.id)
        note(request, session, action, f"{repo.name}: {comment}")
        announce(repo, session.user.id, session.user.label, new, comment)
        return new

    # --- Klonen und Pushen ---------------------------------------------------------------

    def authenticate(username: str, secret: str) -> Access | None:
        if user_of is None:
            return None
        token = repos.find_token(secret, utc_now())
        user = user_of(token.user_id) if token is not None else None
        if (
            token is None
            or user is None
            or user.username.casefold() != username.strip().casefold()
            or user.must_change_password
            or not user.can_use(GIT_APP)
            or (account_ok is not None and not account_ok(user))
        ):
            return None
        return Access(user, token.can_write and user.within(GIT_APP).can_write)

    def on_push(repo: RepoRow, access: Access, updates: Sequence[RefUpdate], ip: str) -> None:
        now = utc_now()
        user = access.user
        for update in updates:
            is_main = update.ref == MAIN_REF
            repos.record_push(
                repo.id,
                user.username,
                VIA_GIT,
                update.ref,
                update.old,
                update.new,
                update.forced,
                now,
                head=update.new if is_main else None,
            )
            name = update.ref.removeprefix("refs/heads/").removeprefix("refs/")
            action = (
                "Git: Branch löschen"
                if not update.new
                else "Git: Verlauf überschreiben"
                if update.forced
                else "Git: Push"
            )
            target = (
                f"{repo.name} {name} {update.old[:8] or 'neu'} → {update.new[:8] or 'gelöscht'}"
            )
            logger.info("%s: %s von %s", action, target, user.username)
            if update.new:
                index_range(repo.id, update.new, update.old)
            if is_main:
                index_files(repo.id)
            if audit is not None:
                audit.record(user.username, ip, action, target=target)
            if is_main and update.new:
                found = store.commit(repo.id, update.new)
                announce(repo, user.id, user.label, update.new, found.summary if found else "")

    app.state.http = GitHttp(
        prefix=PREFIX,
        store=store,
        repos=repos,
        authenticate=authenticate,
        on_push=on_push,
        max_bytes=max_bytes,
        throttle=keep(
            settings.database_path,
            "throttle.git",
            lambda: LoginThrottle(max_failures=10, window_seconds=900),
        ),
        client_ip=_scope_ip,
    )

    # --- Liste und Anlegen ---------------------------------------------------------------

    def index_page(
        request: Request,
        session: Session,
        *,
        status_code: int = 200,
        error: str = "",
        values: dict[str, str] | None = None,
    ) -> Response:
        archived = request.query_params.get("archived") == "1"
        return render(
            request,
            "index.html",
            session,
            status_code=status_code,
            repos=repos.all(archived=archived),
            archived=archived,
            watched=repos.watched_ids(session.user.id),
            error=error,
            values=values or {"team": "", "name": "", "description": ""},
        )

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, session: SessionDep) -> Response:
        return index_page(request, session)

    @app.post("/new")
    async def new(request: Request, session: SessionDep) -> Response:
        values = await posted(request, session, "team", "name", "description")

        def handle() -> Response:
            team = " ".join(values["team"].split())
            try:
                if not team or len(team) > MAX_TEAM:
                    raise ValueError(f"Das {TERM.one} fehlt oder ist zu lang.")
                teamscope.check_allowed(team)
                name = check_name(values["name"])
                description = " ".join(values["description"].split())[:MAX_DESCRIPTION]
                repo_id = repos.create(team, name, description, session.user.username, utc_now())
            except ValueError as exc:
                return index_page(request, session, status_code=400, error=str(exc), values=values)
            try:
                store.create(repo_id)
            except OSError as exc:
                repos.remove(repo_id)
                logger.error("Git: Ordner nicht angelegt (%s)", type(exc).__name__)
                return index_page(
                    request,
                    session,
                    status_code=500,
                    error="Der Ordner des Repositorys ließ sich im Datenordner nicht anlegen.",
                    values=values,
                )
            note(request, session, "Git: Repository anlegen", f"{name} ({team})")
            return RedirectResponse(f"{PREFIX}/r/{name}/?msg=created", status_code=303)

        return await run_in_threadpool(handle)

    ctx = GitContext(
        database=database,
        store=store,
        repos=repos,
        files=files,
        render=render,
        note=note,
        load=load,
        locate=locate,
        repo_context=repo_context,
        base_url=base_url,
        save=save,
        merge=merge,
        inform=inform,
        max_bytes=max_bytes,
        linker=linker,
        followups=followups,
    )
    app.include_router(tokens.create_router(ctx))
    app.include_router(read.create_router(ctx))
    app.include_router(write.create_router(ctx))
    app.include_router(edit.create_router(ctx))
    app.include_router(mr.create_router(ctx))
    return app
