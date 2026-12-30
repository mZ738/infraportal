"""Kalender-Abos (seit 3.68.0): Link erzeugen und beenden unter „Mein Konto“, Abruf als ICS.

Erzeugen und Beenden ändern nur das eigene Konto und sind deshalb auch mit „Nur-Lesen“ erlaubt
(``own_account_post``). Der Abruf braucht keine Sitzung, nur den Schlüssel im Link; geliefert
wird mit den Rechten, die der Benutzer im Moment des Abrufs hat (calendarfeed.py).

Seit dem Kalender des Portals gibt es zwei Abos: die Abläufe der Zertifikate und „alle“, das
jede Quelle des Kalenders trägt, die der Benutzer beim Abruf sehen darf
(``calendar_sources.py``). Dieses Modul hängt auch die Seite des Kalenders ein
(``calendar_all.py``): ``web/app.py`` ist an der Obergrenze von 600 Zeilen.

Seit 4.13.0 nimmt das Abo „alle“ Filter als Zusatz am Link an: ``nur`` (Quellen), ``aus``
(ausgeblendete Quellen), ``team`` (Sachgebiet) und ``meine`` (von den Aufgaben nur die eigenen).
Derselbe Link lässt sich so mehrfach abonnieren, je Thema ein Kalender. Ein Filter engt nur
ein: Rechte und Sachgebiete des Benutzers gelten zuerst, Unbekanntes oder Fremdes ergibt einen
leeren Kalender.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from urllib.parse import quote, urlencode, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import teamscope
from ..audit import note
from ..calendarfeed import FEED_ALL, FEED_CERTIFICATES, FEEDS, CalendarFeeds, ics_calendar
from ..certificates.calendar import events, is_current, now_local
from ..config import CERTIFICATES_APP, TASKS_APP
from ..db import utc_now
from ..repository import Session, User
from ..scope import CALENDAR_PAGE
from ..team_term import TERM
from ..ui.kit import recorded
from . import calendar_all
from .calendar_all import MAX_SOURCES, clean_team, hidden_keys, team_names, wants_mine
from .calendar_sources import SOURCES, CalendarSources, Entry, Source, feed_events, feed_range
from .context import PortalContext

FEED_TITLES = {FEED_CERTIFICATES: "Zertifikate: Abläufe", FEED_ALL: "Portal: alle Termine"}
FEED_PAGES = {FEED_CERTIFICATES: f"/{CERTIFICATES_APP}/kalender", FEED_ALL: CALENDAR_PAGE}


NO_SOURCE = "keine Quelle"
MINE_TITLE = "Meine Aufgaben"
TASKS_KEY = next(source.key for source in SOURCES if source.app == TASKS_APP)


def feed_path(feed: str, key: str) -> str:
    return f"/kalender/{feed}/{key}.ics"


@dataclass(frozen=True)
class FeedFilter:
    """Filter des Abos „alle“ aus der Adresse; es stehen nur bekannte Kennungen darin."""

    only: tuple[str, ...] | None
    """``nur``: nur diese Quellen. ``None`` heißt nicht angegeben; leer heißt, dass keine der
    angegebenen Kennungen bekannt ist: Dann liefert das Abo nichts."""
    hidden: tuple[str, ...]
    """``aus``: diese Quellen nicht. Leer, sobald ``nur`` angegeben ist (``nur`` hat Vorrang)."""
    team: str
    """``team``: Sachgebiet, wie angegeben (begrenzt). Ob es eines gibt, das der Benutzer
    sehen darf, zeigt sich erst beim Abruf."""
    mine: bool = False
    """``meine``: von den Aufgaben nur die, für die der Benutzer verantwortlich ist oder an
    denen er mitwirkt. Gilt nur, wenn der Filter die Aufgaben nicht ausschließt."""

    @classmethod
    def parse(cls, nur: str = "", aus: str = "", team: str = "", meine: str = "") -> FeedFilter:
        only = hidden_keys(nur[:MAX_SOURCES], SOURCES) if nur.strip() else None
        hidden = hidden_keys(aus[:MAX_SOURCES], SOURCES) if only is None else ()
        tasks = TASKS_KEY not in hidden if only is None else TASKS_KEY in only
        return cls(only, hidden, clean_team(team), tasks and wants_mine(meine))

    def __bool__(self) -> bool:
        return self.only is not None or bool(self.hidden) or bool(self.team) or self.mine

    def select(self, available: Sequence[Source]) -> tuple[Source, ...]:
        """Die Quellen des Abos: nie mehr als ``available``, die Quellen des Benutzers."""
        if self.only is not None:
            return tuple(source for source in available if source.key in self.only)
        return tuple(source for source in available if source.key not in self.hidden)

    def named(self, chosen: Sequence[Source]) -> tuple[Source, ...] | None:
        """Quellen, nach denen Kalender und Datei heißen; ``None`` ohne Filter auf Quellen.

        Mit ``nur`` die verlangten, auch wenn der Benutzer eine davon gerade nicht öffnen darf:
        Der Name des Kalenders bleibt so derselbe, wenn sich Rechte ändern."""
        if self.only is not None:
            return tuple(source for source in SOURCES if source.key in self.only)
        return tuple(chosen) if self.hidden else None

    def title(self, chosen: Sequence[Source], team: str | None) -> str:
        """Name des Kalenders (``X-WR-CALNAME``). ``team`` ist die im Portal bekannte
        Schreibweise des Sachgebiets oder ``None``; die Eingabe selbst steht nie im Namen."""
        named = self.named(chosen)
        if named is None:
            title = FEED_TITLES[FEED_ALL] + (", nur meine Aufgaben" if self.mine else "")
        else:
            titles = (
                MINE_TITLE if self.mine and source.key == TASKS_KEY else source.title
                for source in named
            )
            title = "Portal: " + (", ".join(titles) or NO_SOURCE)
        return f"{title} ({team or f'unbekanntes {TERM.one}'})" if self.team else title

    def filename(self, chosen: Sequence[Source]) -> str:
        """Dateiname für ``Content-Disposition``: nur feste Wörter, nie eine Eingabe."""
        named = self.named(chosen)
        parts = [FEED_ALL]
        if named is not None:
            parts += [source.key for source in named] or ["leer"]
        if self.mine:
            parts.append("meine")
        if self.team:
            parts.append(TERM.one.lower())
        return "-".join(parts) + ".ics"

    def query(self) -> str:
        """Zusatz für den Link (mit ``?``), leer ohne Filter."""
        found: dict[str, str] = {}
        if self.only is not None:
            found["nur"] = ",".join(self.only)
        if self.hidden:
            found["aus"] = ",".join(self.hidden)
        if self.team:
            found["team"] = self.team
        if self.mine:
            found["meine"] = "1"
        return "?" + urlencode(found, quote_via=quote, safe=",") if found else ""


@dataclass(frozen=True)
class FeedLink:
    """Ein fertiger Link mit Filter, zum Kopieren auf der Seite nach dem Erzeugen."""

    key: str
    """Für die Kennung des Feldes; nur feste Werte."""
    label: str
    url: str


def create_router(ctx: PortalContext, account_ok: Callable[[User], bool]) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    feeds = CalendarFeeds(ctx.database)
    sources = CalendarSources(ctx.database, settings, ctx.certificate_repository)
    router.include_router(calendar_all.create_router(ctx, sources))

    def base(request: Request) -> str:
        return settings.base_url or str(request.base_url).rstrip("/")

    def known(feed: str) -> str:
        if feed not in FEEDS or (feed == FEED_CERTIFICATES and ctx.certificates_app is None):
            raise StarletteHTTPException(status_code=404)
        return feed

    def may(user: User, feed: str) -> bool:
        """Zertifikate: Zugang zur Anwendung. Alle Termine: mindestens eine Quelle."""
        if feed == FEED_ALL:
            return bool(sources.available(user))
        return user.can_use(CERTIFICATES_APP)

    def page_of(feed: str) -> str:
        return FEED_PAGES.get(feed, FEED_PAGES[FEED_CERTIFICATES])

    def filtered_links(user: User, url: str, form: dict[str, str]) -> list[FeedLink]:
        """Fertige Links für das Abo „alle“: je Quelle des Benutzers einer und, wenn er von
        der Seite des Kalenders mit Filtern kommt, einer für diese Ansicht."""
        available = sources.available(user)
        found: list[FeedLink] = []
        team = clean_team(form.get("team", ""))
        if team and user.teams is not None:
            # Ein Eingeschränkter bekommt nur einen Link für ein eigenes Sachgebiet.
            wanted = team.casefold()
            team = next((own for own in user.teams if own.casefold() == wanted), "")
        off = hidden_keys(form.get("aus", "")[:MAX_SOURCES], available)
        has_tasks = any(source.key == TASKS_KEY for source in available)
        mine = has_tasks and TASKS_KEY not in off and wants_mine(form.get("meine", ""))
        view = FeedFilter(None, off, team, mine)
        if view:
            found.append(FeedLink("ansicht", "Abo für die aktuelle Ansicht", url + view.query()))
        found += [
            FeedLink(source.key, source.title, url + FeedFilter((source.key,), (), "").query())
            for source in available
        ]
        if has_tasks:
            own = FeedFilter((TASKS_KEY,), (), "", mine=True)
            found.append(FeedLink("meine", MINE_TITLE, url + own.query()))
        return found

    @router.post("/account/kalender/{feed}", response_class=HTMLResponse)
    async def feed_create(request: Request, feed: str) -> Response:
        # Erst Anmeldung und Token, dann der Kalender (Reihenfolge wie überall im Portal).
        session = await run_in_threadpool(ctx.current_session, request)
        if session is None:
            return ctx.login_redirect(page_of(feed))
        form = await ctx.read_form(request, session.csrf_token)
        feed = known(feed)
        if not await run_in_threadpool(may, session.user, feed):
            raise StarletteHTTPException(status_code=403)
        key = await run_in_threadpool(feeds.create, session.user.id, feed, utc_now())
        url = base(request) + feed_path(feed, key)
        links = (
            await run_in_threadpool(filtered_links, session.user, url, form)
            if feed == FEED_ALL
            else []
        )
        await run_in_threadpool(
            note,
            request,
            ctx.audit,
            session.user.username,
            "Kalender-Abo: Link erzeugen",
            target=FEED_TITLES[feed],
        )
        response = await run_in_threadpool(
            lambda: ctx.render(
                request,
                "calendar_feed.html",
                session,
                active="account",
                title=FEED_TITLES[feed],
                url=url,
                links=links,
                back=FEED_PAGES[feed],
                plain_http=urlsplit(base(request)).scheme != "https",
            )
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.post("/account/kalender/{feed}/loeschen", response_class=HTMLResponse)
    async def feed_revoke(request: Request, feed: str) -> Response:
        session = await run_in_threadpool(ctx.current_session, request)
        if session is None:
            return ctx.login_redirect(page_of(feed))
        await ctx.read_form(request, session.csrf_token)
        feed = known(feed)

        def fallback(request: Request, session: Session, action: str, target: str) -> None:
            note(request, ctx.audit, session.user.username, action, target=target)

        def handle() -> None:
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung. Ohne Abo gab es
            # nie einen Eintrag; deshalb vorher prüfen, denn die Löschung schreibt ihn auch,
            # wenn sie nichts trifft.
            if feeds.state(session.user.id, feed) is None:
                return
            with recorded(fallback, request, session, "Kalender-Abo: beenden", FEED_TITLES[feed]):
                feeds.revoke(session.user.id, feed)

        await run_in_threadpool(handle)
        return ctx.redirect(FEED_PAGES[feed] + "?msg=feed_revoked")

    def user_for(key: str, feed: str) -> User | None:
        user_id = feeds.user_for(key, feed, utc_now())
        user = ctx.repository.active_user(user_id) if user_id is not None else None
        if user is None or user.must_change_password or not may(user, feed) or not account_ok(user):
            return None
        return user

    def certificates_ics(user: User, request: Request) -> str:
        tz = settings.certificates.display_timezone
        now = utc_now()
        today = now_local(now, tz)
        # Wie in einer Sitzung: Eingeschränkte sehen nur ihre Sachgebiete (teamscope.py).
        guard = teamscope.restricted(user.teams) if user.teams is not None else nullcontext()
        with guard:
            certificates = [
                c
                for c in ctx.certificate_repository.list_certificates()
                if is_current(c, today, tz)
            ]
        link = settings.certificates.base_url or base(request) + f"/{CERTIFICATES_APP}"
        host = urlsplit(base(request)).hostname or "portal"
        return ics_calendar(
            FEED_TITLES[FEED_CERTIFICATES], events(certificates, tz, link, host), now
        )

    def all_ics(user: User, request: Request, wanted: FeedFilter) -> tuple[str, str]:
        """Das Abo „alle“ und sein Dateiname. Erst die Rechte, dann der Filter: ``chosen`` ist
        eine Auswahl aus den Quellen des Benutzers, gelesen wird mit seinen Sachgebieten."""
        now = utc_now()
        first, last, plans = feed_range(now_local(now, settings.display_timezone))
        chosen = wanted.select(sources.available(user))
        team: str | None = None
        # Wie in einer Sitzung: Eingeschränkte sehen nur ihre Sachgebiete (teamscope.py).
        guard = teamscope.restricted(user.teams) if user.teams is not None else nullcontext()
        with guard:
            found: list[Entry] = (
                sources.entries(user, chosen, first, last, plans=plans, mine=wanted.mine)
                if chosen
                else []
            )
            if wanted.team:
                # Nur ein Sachgebiet, das das Portal kennt und das der Benutzer sehen darf;
                # sonst bleibt der Kalender leer (ein fremdes ist von einem falsch
                # geschriebenen nicht zu unterscheiden).
                listed = ctx.suggestion_store.for_forms().get("team", [])
                key = wanted.team.casefold()
                team = next((n for n in team_names(listed, found) if n.casefold() == key), None)
                found = [entry for entry in found if entry.in_team(team)] if team else []
        host = urlsplit(base(request)).hostname or "portal"
        text = ics_calendar(
            wanted.title(chosen, team), feed_events(found, base(request), host), now
        )
        return text, wanted.filename(chosen)

    @router.get("/kalender/{feed}/{key}.ics")
    def feed_ics(
        request: Request,
        feed: str,
        key: str,
        nur: str = "",
        aus: str = "",
        team: str = "",
        meine: str = "",
    ) -> Response:
        feed = known(feed)
        user = user_for(key, feed)
        if user is None:
            raise StarletteHTTPException(status_code=404)
        if feed == FEED_ALL:
            text, filename = all_ics(user, request, FeedFilter.parse(nur, aus, team, meine))
        else:
            # Das Abo der Zertifikate kennt keine Filter; ein Zusatz am Link ändert nichts.
            text, filename = certificates_ics(user, request), f"{feed}.ics"
        return Response(
            text,
            media_type="text/calendar; charset=utf-8",
            headers={
                "Cache-Control": "private, no-store",
                "Content-Disposition": f'inline; filename="{filename}"',
            },
        )

    return router
