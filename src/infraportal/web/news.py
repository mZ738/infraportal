"""Neuigkeiten des Portals (news.py): Seite ``/news``, Leiste hinter dem runden Knopf der
Portalleiste und die Formulare der Admins unter ``/admin/news``.

Lesen darf jeder angemeldete Benutzer, was :func:`infraportal.news.scope_of` ihm zugesteht.
Schreiben dürfen nur Admins (``admin_session``: 403 für alle anderen, auch bei direktem POST).

„Gesehen“ wird an zwei Stellen gemerkt: beim Aufruf der Seite ``/news`` und beim Öffnen der
Leiste (ein ``<dialog>``, den ``news.js`` anlegt). Sie lädt ihren Inhalt per POST mit
CSRF-Token von ``/news/panel``; ein Link aus fremder Quelle kann die Beiträge damit nicht als
gesehen markieren. Beide Antworten zeigen die Marken
„Neu“ noch dieses eine Mal und merken erst danach.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import edits, news
from ..fielderrors import FormError
from ..paging import paginate
from ..repository import Session, User
from .common import _client_ip
from .context import PortalContext

_FORM_FIELDS = 6
"""csrf_token, topic, title, body, action und eine Reserve."""
_FORM_PART_SIZE = 8 * news.MAX_BODY
"""Der Text darf 4000 Zeichen haben, in UTF-8 bis zu vier Byte je Zeichen. Was darüber
hinausgeht, meldet das Formular am Feld; erst weit darüber bricht das Lesen ab."""


def install(app: FastAPI, ctx: PortalContext) -> Callable[[User], int]:
    """Hängt die Routen ein und liefert die Zählung für die Plakette der Leiste."""
    settings = ctx.settings
    store = news.NewsStore(ctx.database)
    current_session = ctx.current_session
    admin_session = ctx.admin_session
    render = ctx.render
    router = APIRouter()

    def unread(user: User) -> int:
        return store.unread(user, news.scope_of(user, settings.apps))

    def titles() -> dict[str, str]:
        return {topic.key: topic.title for topic in news.topics(settings.apps)}

    def view(session: Session, posts: list[news.Post]) -> dict[str, Any]:
        """Was Seite und Leiste zu den Beiträgen brauchen."""
        since = store.since(session.user)
        return {
            "posts": posts,
            "new_ids": {post.id for post in posts if store.is_new(post, session.user, since)},
            "topic_titles": titles(),
            "app_paths": {app.id: app.path + "/" for app in settings.apps},
            "general": news.GENERAL,
        }

    @router.get("/news", response_class=HTMLResponse)
    def news_page(request: Request) -> Response:
        session = current_session(request)
        if session is None:
            return ctx.login_redirect("/news")
        scope = news.scope_of(session.user, settings.apps)
        counts = store.topic_counts(scope)
        known = titles()
        # Filter: nur Themen mit sichtbaren Beiträgen. Alles andere (unbekannt, nicht
        # freigegeben, leer) zeigt die ganze Liste, ohne zu verraten, ob es dort etwas gibt.
        wanted = request.query_params.get("thema", "")[:40]
        topic = wanted if wanted in counts else ""
        total = counts.get(topic, 0) if topic else sum(counts.values())
        page = paginate(total, request.query_params.get("page"), news.PAGE_SIZE)
        posts = store.posts(scope, topic=topic, limit=page.size, offset=page.start)

        def page_url(number: int) -> str:
            query = {"thema": topic, "page": str(number) if number > 1 else ""}
            query = {key: value for key, value in query.items() if value}
            return "/news" + ("?" + urlencode(query) if query else "")

        filters = sorted(
            ((key, known.get(key, key), count) for key, count in counts.items()),
            key=lambda item: (item[0] != news.GENERAL, item[1].casefold()),
        )
        context = view(session, posts)
        response = render(
            request,
            "news.html",
            session,
            active="news",
            topic=topic,
            filters=filters,
            total=sum(counts.values()),
            pager_page=page,
            page_url=page_url,
            **context,
        )
        # Erst nach dem Rendern: Die Marken „Neu“ stehen bei diesem Aufruf noch da. Geschrieben
        # wird nur, wenn es etwas zu merken gibt.
        if store.unread(session.user, scope):
            store.mark_seen(session.user)
        return response

    @router.post("/news/panel", response_class=HTMLResponse)
    async def news_panel(request: Request) -> Response:
        """Inhalt der Leiste als HTML-Fragment; merkt danach „gesehen“. POST mit CSRF-Token,
        weil der Aufruf etwas ändert. Jede Rolle darf das, auch „Nur-Lesen“ (READ_ONLY_POSTS)."""
        session = await run_in_threadpool(current_session, request)
        if session is None:
            return ctx.login_redirect("/news")
        await ctx.read_form(request, session.csrf_token, max_fields=2)

        def answer() -> Response:
            scope = news.scope_of(session.user, settings.apps)
            posts = store.posts(scope, limit=news.PANEL_SIZE)
            response = render(request, "_news_panel.html", session, **view(session, posts))
            if store.unread(session.user, scope):
                store.mark_seen(session.user)
            response.headers["Cache-Control"] = "no-store"
            return response

        return await run_in_threadpool(answer)

    # --- Schreiben: nur Admins -----------------------------------------------------------------

    def post_or_404(raw: str) -> news.Post:
        number = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 10 else 0
        post = store.get(number) if number else None
        if post is None:
            raise StarletteHTTPException(status_code=404)
        return post

    def post_values(post: news.Post) -> dict[str, str]:
        return {"topic": post.topic, "title": post.title, "body": post.body}

    def form_page(
        request: Request,
        session: Session,
        post: news.Post | None,
        values: dict[str, str],
        *,
        error: ValueError | None = None,
    ) -> Response:
        known = list(news.topics(settings.apps))
        if post is not None and post.topic not in {topic.key for topic in known}:
            # Die Anwendung des Beitrags ist inzwischen ausgeschaltet: Das Thema bleibt wählbar.
            known.append(news.Topic(post.topic, f"{post.topic} (ausgeschaltet)"))
        return render(
            request,
            "news_form.html",
            session,
            active="news",
            post=post,
            values=values,
            topics=known,
            error=error,
            max_title=news.MAX_TITLE,
            max_body=news.MAX_BODY,
            status_code=getattr(error, "status_code", 400) if error else 200,
        )

    @router.get("/admin/news/new", response_class=HTMLResponse)
    def news_new_form(request: Request) -> Response:
        session = admin_session(request)
        if session is None:
            return ctx.login_redirect("/admin/news/new")
        return form_page(request, session, None, {"topic": news.GENERAL})

    @router.get("/admin/news/{post_id}/edit", response_class=HTMLResponse)
    def news_edit_form(request: Request, post_id: str) -> Response:
        session = admin_session(request)
        if session is None:
            return ctx.login_redirect("/news")
        post = post_or_404(post_id)
        return form_page(request, session, post, edits.marked(post_values(post)))

    async def save(request: Request, post_id: str | None) -> Response:
        session = await run_in_threadpool(admin_session, request)
        if session is None:
            return ctx.login_redirect("/news")
        form = await ctx.read_form(
            request, session.csrf_token, max_fields=_FORM_FIELDS, max_part_size=_FORM_PART_SIZE
        )
        values = {key: form.get(key, "") for key in ("topic", "title", "body", edits.SEEN)}
        publish = form.get("action", "") != "draft"
        actor, ip = session.user.username, _client_ip(request)

        def run() -> Response:
            post = post_or_404(post_id) if post_id is not None else None
            try:
                topic, title, body = news.clean_post(
                    values["topic"],
                    values["title"],
                    values["body"],
                    news.topics(settings.apps),
                    keep=post.topic if post else "",
                )
            except FormError as exc:
                return form_page(request, session, post, values, error=exc)
            if post is None:
                store.create(topic, title, body, publish=publish, actor=actor, ip=ip)
            else:
                fields = {
                    "topic": edits.Field(
                        "Thema", {known.key: known.title for known in news.topics(settings.apps)}
                    ),
                    "title": "Titel",
                    "body": "Text",
                }
                try:
                    with edits.guard(
                        ctx.database,
                        f"news/{post.id}",
                        lambda: post_values(post_or_404(str(post.id))),
                        values,
                        fields,
                        session,
                    ):
                        store.update(
                            post.id, topic, title, body, publish=publish, actor=actor, ip=ip
                        )
                except edits.EditConflictError as exc:
                    return form_page(request, session, post, exc.values, error=exc)
            return ctx.redirect("/news?msg=" + ("news_published" if publish else "news_draft"))

        return await run_in_threadpool(run)

    @router.post("/admin/news/new", response_class=HTMLResponse)
    async def news_new(request: Request) -> Response:
        return await save(request, None)

    @router.post("/admin/news/{post_id}/edit", response_class=HTMLResponse)
    async def news_edit(request: Request, post_id: str) -> Response:
        return await save(request, post_id)

    @router.post("/admin/news/{post_id}/delete", response_class=HTMLResponse)
    async def news_delete(request: Request, post_id: str) -> Response:
        session = await run_in_threadpool(admin_session, request)
        if session is None:
            return ctx.login_redirect("/news")
        form = await ctx.read_form(request, session.csrf_token, max_fields=3)
        actor, ip = session.user.username, _client_ip(request)

        def run() -> Response:
            post = post_or_404(post_id)
            if form.get("confirm") != "1":
                return ctx.redirect("/news?msg=news_confirm")
            store.delete(post.id, actor=actor, ip=ip)
            return ctx.redirect("/news?msg=news_deleted")

        return await run_in_threadpool(run)

    app.include_router(router)
    return unread
