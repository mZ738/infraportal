"""Ticket-Übersicht: liegengebliebene Tickets aus Azure DevOps (seit 3.23.0).

Nur lesend gegenüber Azure DevOps. Der Stand kommt aus einem Abruf im Hintergrund; gespeichert
werden Tickets ohne Personen und Zählerstände je Tag. Name, Konto und Mailadresse der
Zugewiesenen liest die Anwendung erst auf Knopfdruck, nur für Benutzer mit der Rolle
„Benutzer“ und für Leitungen, und hält den Abruf im Änderungsprotokoll fest.

Hier: Dienste, Vorlagen, gemeinsame Helfer und die Router.
"""

from __future__ import annotations

from datetime import date, timedelta
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from ...audit import AuditLog
from ...audit import note as audit_note
from ...config import Settings
from ...db import Database, utc_now
from ...integrations.azuredevops.client import AzureDevOpsError
from ...jobs import JOB_TICKETBOARD, last_runs
from ...paging import page_url, paginate
from ...repository import Session
from ...ui.kit import install_error_page, install_security, make_templates, page_context
from .. import people as persons
from ..lead_view import FEW, days_text, lead_view
from ..leadtime import MONTHS_BACK, LeadRepository
from ..people import Person
from ..repository import BoardRepository
from ..state_view import SPARK_HEIGHT, SPARK_WIDTH, matrix, project_rows
from ..states import AGE_TITLES, StateRepository
from ..sync import BoardClient, BoardSync
from ..tickets import Rated, rate
from ..view import (
    HISTORY_DAYS,
    PAGE_SIZE,
    SHOW_TITLES,
    TAB_HISTORY,
    TAB_LEAD,
    TAB_PEOPLE,
    TAB_PROJECTS,
    TAB_STATES,
    TAB_TICKETS,
    TAB_TITLES,
    Filter,
    by_person,
    by_project,
    history,
    tally,
)
from . import board, export, fetch
from .common import (
    _FLASH,
    _MAX_BODY_BYTES,
    _PACKAGE_DIR,
    PREFIX,
    may_ask_everyone,
    may_see_people,
)
from .context import BoardContext


def create_app(
    settings: Settings,
    database: Database,
    *,
    client: BoardClient | None = None,
    audit: AuditLog | None = None,
) -> FastAPI:
    config = settings.ticketboard
    devops = settings.azure_devops
    zone = settings.display_timezone
    repository = BoardRepository(database)
    states = StateRepository(database)
    leads = LeadRepository(database)
    configured = client is not None and devops is not None
    sync = (
        BoardSync(
            client,
            repository,
            config,
            database,
            due_field=devops.due_date_field if devops is not None else "",
            zone=zone,
        )
        if client is not None
        else None
    )
    app = FastAPI(title="Ticket-Übersicht", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.repository = repository
    app.state.sync = sync

    templates = make_templates(_PACKAGE_DIR, PREFIX, zone, database=database)
    templates.env.globals["configured"] = configured
    templates.env.globals["show_titles"] = SHOW_TITLES
    templates.env.globals["days_text"] = days_text
    templates.env.globals["age_titles"] = AGE_TITLES
    templates.env.globals["lead_limits"] = (MONTHS_BACK, FEW)
    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")
    install_security(app, PREFIX, _MAX_BODY_BYTES)
    install_error_page(app, templates)

    def work_item_url(project: str, number: int) -> str:
        return devops.work_item_url(project, number) if devops is not None else ""

    templates.env.globals["work_item_url"] = work_item_url

    def today() -> date:
        return utc_now().astimezone(zone).date()

    def rated_tickets() -> list[Rated]:
        """Der gespeicherte Stand, bewertet für heute: nur was seine Frist erreicht hat oder
        dessen Termin vorbei ist."""
        due_known = sync.due_known if sync is not None else False
        now = today()
        found = [rate(ticket, config, due_known, now, zone) for ticket in repository.tickets()]
        return sorted(
            (rated for rated in found if rated.relevant),
            key=lambda r: (-r.days_inactive, r.ticket.id),
        )

    def log(request: Request, session: Session, action: str, target: str) -> None:
        audit_note(request, audit, session.user.username, action, target=target)

    def with_people(
        chosen: Filter, rows: list[Rated], *, limit: int = persons.MAX_TICKETS
    ) -> tuple[dict[int, Person], list[Rated], str]:
        """Liest die Personen der gefilterten Tickets und wendet danach den Personenfilter an."""
        if client is None:
            return {}, rows, "Azure DevOps ist nicht eingerichtet."
        if len(rows) > limit:
            return (
                {},
                rows,
                f"Mehr als {limit} Tickets: bitte erst filtern, z. B. nach Projekt.",
            )
        try:
            found, note = persons.lookup(client, [rated.ticket.id for rated in rows])
        except AzureDevOpsError as exc:
            return {}, rows, f"Personen nicht lesbar: {exc}"
        if chosen.person:
            rows = [
                rated
                for rated in rows
                if (person := found.get(rated.ticket.id)) is not None
                and person.matches(chosen.person)
            ]
        if chosen.no_mail and note:
            # Ohne lesbare Adressen sähe jede Person aus, als fehlte ihr eine.
            note += " Der Filter „Nur ohne E-Mail-Adresse“ wirkt deshalb nicht."
        elif chosen.no_mail:
            rows = [
                rated
                for rated in rows
                if (person := found.get(rated.ticket.id)) is not None and not person.mail
            ]
        return found, rows, note

    def render(
        request: Request,
        session: Session,
        chosen: Filter,
        tab: str,
        *,
        people: dict[int, Person] | None = None,
        rows: list[Rated] | None = None,
        note: str = "",
        everything: list[Rated] | None = None,
        everyone: bool = False,
    ) -> Response:
        """Ein Reiter der Seite; gerechnet wird nur, was er zeigt.

        ``everything`` ist der schon bewertete Stand, wenn der Aufrufer ihn hat: Bis 3.71.0
        bewertete „Personen anzeigen“ jedes Ticket zweimal."""
        context = page_context(request, session, _FLASH)
        people_tab = configured and may_see_people(request, session)
        if tab == TAB_PEOPLE and not people_tab:
            tab = TAB_TICKETS
        if everything is None:
            everything = rated_tickets()
        if rows is None:
            rows = [rated for rated in everything if chosen.accepts(rated)]
        # Die Tabelle der Projekte zeigt alle Projekte, auch wenn eines gewählt ist.
        without_project = Filter(show=chosen.show, priority=chosen.priority, term=chosen.term)
        since = today() - timedelta(days=HISTORY_DAYS)
        # Seit 3.28.0: Bestand je Status. Mit gewähltem Projekt dessen Zustände mit Verlauf,
        # sonst alle Projekte je Kategorie.
        state_day = states.last_day() if tab == TAB_STATES else None
        state_rows = (
            project_rows(states, chosen.project, state_day)
            if state_day is not None and chosen.project
            else []
        )
        state_projects, state_categories = (
            matrix(states.on(state_day))
            if state_day is not None and not chosen.project
            else ([], [])
        )
        lead = lead_view(leads, chosen.project, today()) if tab == TAB_LEAD else None
        # Die Auswahl nennt auch Projekte, in denen gerade nichts liegenbleibt.
        names = {r.ticket.project for r in everything} | set(lead.names if lead else ())
        wanted = request.query_params.get("page") if people is None else None
        page = paginate(len(rows), wanted, PAGE_SIZE)

        def link(target: str, **changes: str) -> str:
            """Query-String für einen Reiter mit dem gewählten Filter; „Tickets“ ohne ``tab``."""
            values = chosen.query(**changes)
            if target != TAB_TICKETS:
                values["tab"] = target
            return "?" + urlencode(values) if values else ""

        return templates.TemplateResponse(
            request,
            "index.html",
            {
                **context,
                "chosen": chosen,
                "tab": tab,
                "tabs": [
                    (key, title)
                    for key, title in TAB_TITLES.items()
                    if key != TAB_PEOPLE or people_tab
                ],
                "link": link,
                "rows": rows[page.start : page.end],
                "page": page,
                # Der Anker hält die Liste im Blick: Sonst steht man nach dem Blättern oben.
                "page_url": lambda number: page_url(chosen.query(), number) + "#tickets",
                # Mit Personen gibt es keine Seiten: Ein Link würde die Personen verlieren.
                "hidden_rows": max(len(rows) - PAGE_SIZE, 0) if people is not None else 0,
                "total": tally(rows),
                "projects": by_project(r for r in everything if without_project.accepts(r))
                if tab == TAB_PROJECTS
                else [],
                "project_names": sorted(names, key=str.casefold),
                "priorities": sorted({r.ticket.priority for r in everything if r.ticket.priority}),
                "history": history(repository.counts(since), chosen.project)
                if tab == TAB_HISTORY
                else None,
                "lead": lead,
                "people": people,
                "everyone": everyone,
                "ask_everyone": may_ask_everyone(session),
                "person_tallies": by_person(rows, people) if people is not None else [],
                "note": note,
                "last_run": last_runs(database).get(JOB_TICKETBOARD),
                "running": sync is not None and sync.running,
                "due_known": sync.due_known if sync is not None else False,
                "interval_minutes": config.interval_minutes,
                "query": urlencode(chosen.query()),
                "state_day": state_day,
                "state_rows": state_rows,
                "state_projects": state_projects,
                "state_categories": state_categories,
                "state_spark": (SPARK_WIDTH, SPARK_HEIGHT),
            },
        )

    ctx = BoardContext(
        zone=zone,
        sync=sync,
        leads=leads,
        render=render,
        rated_tickets=rated_tickets,
        with_people=with_people,
        note=log,
        work_item_url=work_item_url,
        today=today,
    )
    app.include_router(board.create_router(ctx))
    app.include_router(export.create_router(ctx))
    app.include_router(fetch.create_router(ctx))
    return app
