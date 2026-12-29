"""Verwaltung: Suche über alle Einstellungen (seit 3.19.0)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ..runtime_settings import GROUP_AUTO_UPDATE, page_title, tab_of, visible_definitions
from .context import PortalContext
from .settings_notes import setting_url

MAX_HITS = 60
PAGES = (
    ("Benutzer", "/admin/users", "Konten anlegen, Rollen, Passwort, sperren, löschen"),
    ("Berechtigungen", "/admin/permissions", "Rollen vieler Benutzer je Anwendung, Rechte-Tabelle"),
    ("Sitzungen", "/admin/sessions", "angemeldete Benutzer, Sitzung beenden"),
    ("Änderungsprotokoll", "/admin/audit", "wer hat wann was geändert, Audit"),
    (
        "Anwendungen",
        "/admin/apps",
        "ein- und ausschalten, Reihenfolge, Gruppe, Titel und Beschreibung der Kachel",
    ),
    (
        "API-Tokens",
        "/api?tab=tokens",
        "Token für Skripte je Client anlegen, anzeigen, sperren, löschen",
    ),
)
"""Seiten der Verwaltung ohne eigene Einstellungen: Titel, Adresse, Stichworte."""


def create_router(ctx: PortalContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    admin_session = ctx.admin_session
    render = ctx.render
    login_redirect = ctx.login_redirect

    def hits(words: list[str]) -> list[dict[str, str]]:
        titles = {app.id: app.title for app in settings.apps}
        found: list[dict[str, str]] = []
        for title, href, keywords in PAGES:
            if all(word in f"{title} {keywords}".casefold() for word in words):
                found.append(
                    {"title": title, "where": "Verwaltung", "href": href, "help": keywords}
                )
        for definition in visible_definitions(settings.enabled_apps):
            if definition.group == GROUP_AUTO_UPDATE and not settings.auto_update.available:
                continue
            tab = tab_of(definition)
            page = page_title(tab) or titles.get(tab, tab)
            haystack = (
                f"{definition.title} {definition.key} {definition.help} {definition.group} {page}"
            ).casefold()
            if all(word in haystack for word in words):
                found.append(
                    {
                        "title": definition.title,
                        "where": f"{page} → {definition.group}",
                        "href": setting_url(tab, definition.key),
                        "help": definition.help,
                        "key": definition.key,
                    }
                )
        return found

    @router.get("/admin/search", response_class=HTMLResponse)
    def admin_search(request: Request) -> Response:
        """Alle Wörter der Suche müssen in Titel, Schlüssel, Hilfe, Gruppe oder Seite stehen."""
        session = admin_session(request)
        if session is None:
            return login_redirect("/admin/search")
        q = " ".join(request.query_params.get("q", "").split())[:100]
        words = q.casefold().split()
        found = hits(words) if words else []
        return render(
            request,
            "admin_search.html",
            session,
            active="admin",
            admin_tab="search",
            search_q=q,
            hits=found[:MAX_HITS],
            total=len(found),
            max_hits=MAX_HITS,
        )

    return router
