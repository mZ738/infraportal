"""Suche über alle Anwendungen: die Seite ``/search`` (seit 3.24.0).

Arten der Treffer und die Abfrage stehen in ``portalsearch.py``.
"""

from __future__ import annotations

from dataclasses import replace

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from .. import news
from ..config import TASKS_APP
from ..portalsearch import (
    MAX_TERM,
    MAX_WORDS,
    MIN_TERM,
    NEWS,
    NEWS_TITLE,
    PER_KIND,
    Hit,
    Kind,
    Section,
    find,
    kinds,
    like_pattern,
)
from ..repository import Session
from ..tasklinks import RefNames
from .context import PortalContext

__all__ = ["PER_KIND", "Hit", "Kind", "Section", "kinds", "like_pattern"]


def create_router(ctx: PortalContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    devops = settings.azure_devops

    def work_item_url(project: str, number: int) -> str:
        return devops.work_item_url(project, number) if devops is not None else ""

    all_kinds = kinds(
        work_item_url, {topic.key: topic.title for topic in news.topics(settings.apps)}
    )

    def search(
        words: list[str], allowed: dict[str, tuple[str, str]], session: Session
    ) -> list[Section]:
        """Je erlaubter Anwendung die Treffer; jedes Wort muss in einer der Spalten stehen."""
        sections: dict[str, Section] = {}
        # Titel von Aufgaben: ``#``-Verweise als Namen, nur für Anwendungen, die dieser
        # Benutzer öffnen darf; sonst bleibt der gespeicherte Text (wie in der Aufgabe).
        user = session.user
        names = RefNames(ctx.database, lambda app: settings.is_enabled(app) and user.can_use(app))
        with ctx.database.connect() as conn:
            # Seit 4.7.0: angelegte Tickets findet jeder nur die eigenen, Admins alle.
            owner = None if user.is_admin else user.username
            # Neuigkeiten wie auf /news: „Portal allgemein“ und die Themen der Anwendungen,
            # die der Benutzer öffnen darf; Entwürfe nur für Admins.
            visible = news.scope_of(user, settings.apps).where()
            found = find(conn, all_kinds, words, allowed, owner=owner, news=visible)
            for kind, hits, more in found:
                if kind.app == TASKS_APP:
                    hits = [replace(hit, title=names.plain(hit.title)) for hit in hits]
                title, href = allowed.get(kind.app) or (NEWS_TITLE, "/news")
                section = sections.setdefault(kind.app, Section(kind.app, title, href))
                section.kinds.append((kind.label, hits, more))
        return [sections[app] for app in (*allowed, NEWS) if app in sections]

    @router.get("/search", response_class=HTMLResponse)
    def portal_search(request: Request) -> Response:
        session = ctx.current_session(request)
        if session is None:
            return ctx.login_redirect("/search")
        q = " ".join(request.query_params.get("q", "").split())[:MAX_TERM]
        words = q.split()[:MAX_WORDS]
        allowed = {
            app.id: (app.title, app.path + "/")
            for app in settings.apps
            if session.user.can_use(app.id)
        }
        long_enough = len(q) >= MIN_TERM
        sections = search(words, allowed, session) if long_enough else []
        return ctx.render(
            request,
            "search.html",
            session,
            active="search",
            search_q=q,
            sections=sections,
            total=sum(section.count for section in sections),
            too_short=bool(q) and not long_enough,
            per_kind=PER_KIND,
            searched=[
                *(allowed[app][0] for app in allowed if app in {k.app for k in all_kinds}),
                NEWS_TITLE,
            ],
        )

    return router
