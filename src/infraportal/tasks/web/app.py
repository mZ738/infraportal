"""Aufgaben: Dienste, Vorlagen, gemeinsame Helfer und die Router."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date, datetime
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import teamscope
from ...audit import AuditLog
from ...audit import note as audit_note
from ...bulkedit import MODES
from ...config import TASKS_APP, Settings
from ...db import Database, utc_now
from ...expirytasks import KIND_TITLES
from ...monthrules import MAX_OFFSET_DAYS, NTH, WEEKDAYS
from ...repository import Session
from ...tasklinks import (
    OwnTicketSource,
    RefNames,
    TaskTicket,
    TicketFactsReader,
    targets_for,
)
from ...ui.kit import install_error_page, install_security, make_templates, page_context
from .. import mentions
from ..models import (
    ARCHIVE_DAYS,
    BLOCKABLE,
    MAX_BLOCKED_REASON,
    MAX_BLOCKERS,
    PRIORITY_TITLES,
    PROGRESS_CHOICES,
    STATUS_TITLES,
    Person,
    Task,
    TicketDigits,
)
from ..notify import Message, PrefsStore, Send, TaskNotifier
from ..options import OptionStore
from ..presets import PresetRepository
from ..recurrence import RECURRENCE_TITLES
from ..repository import TaskRepository
from ..ticketsync import TicketSync
from . import (
    actions,
    lists,
    own_tickets,
    pages,
    planning,
    preset_task,
    presets,
    teamlist,
)
from .common import _MAX_BODY_BYTES, _PACKAGE_DIR, PREFIX, flash_messages, initials, logger
from .context import TasksContext


def create_app(
    settings: Settings,
    database: Database,
    *,
    audit: AuditLog | None = None,
    team_choices: Callable[[], list[str]] | None = None,
    tenant_choices: Callable[[], list[str]] | None = None,
    channel_users: Callable[[], set[int]] | None = None,
    notifications_on: bool = False,
    send: Send | None = None,
    tickets_of: Callable[[int], list[TaskTicket]] | None = None,
    ticket_url: Callable[[int], str] | None = None,
    ticket_facts: TicketFactsReader | None = None,
    task_backlinks: Callable[..., object] | None = None,
    own_ticket_source: OwnTicketSource | None = None,
) -> FastAPI:
    """``channel_users`` liefert die Benutzer mit eingeschaltetem Standardziel (Mein Konto →
    Benachrichtigungen); ``notifications_on`` sagt, ob die Anwendung Monitoring läuft, deren
    persönliche Ziele diese Anwendung nutzt. ``send`` stellt eine
    Nachricht an das Standardziel zu (seit Stufe 2); ohne ``send`` verschickt die Anwendung
    nichts. ``tickets_of`` liefert die Tickets, die aus einer Aufgabe heraus über die Anwendung
    Tickets angelegt wurden (seit Stufe 3). ``ticket_facts`` liest seit 3.55.0 Typ, Status,
    Mandant und Zuweisung dieser Tickets aus Azure DevOps. ``task_backlinks`` liefert seit
    3.52.0 die Dokumente, die auf eine Aufgabe verweisen. ``own_ticket_source`` liest die
    Tickets, die einer Person in Azure DevOps zugewiesen sind, mit ihrem eigenen Zugriffstoken
    (Wahl „Tickets“ oder „Beides“ auf „Meine Aufgaben“); ohne Anbindung None."""
    repository = TaskRepository(database)
    zone = settings.display_timezone
    app = FastAPI(title="Aufgaben", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.repository = repository
    prefs = PrefsStore(database)
    # Mein Konto → Benachrichtigungen liest und setzt hierüber die Schalter; den für die Tickets
    # in der Tagesübersicht zeigt die Seite nur mit der Anbindung für eigene Tickets.
    app.state.prefs = prefs
    app.state.digest_tickets = own_ticket_source is not None
    targets = channel_users or set
    notifier = (
        TaskNotifier(
            database,
            repository,
            send=send,
            targets=targets,
            zone=zone,
            daily_time=settings.tasks_daily_time,
            base_url=settings.base_url or "",
            own_tickets=own_ticket_source,
        )
        if send is not None and notifications_on
        else None
    )
    app.state.daily = notifier
    teams_of = team_choices or (lambda: [])

    templates = make_templates(
        _PACKAGE_DIR,
        PREFIX,
        zone,
        database=database,
        team_choices=teams_of,
        task_backlinks=task_backlinks,
    )
    templates.env.globals.update(
        status_titles=STATUS_TITLES,
        # Seit 3.65.0: blockiert.
        blockable=BLOCKABLE,
        max_blocked_reason=MAX_BLOCKED_REASON,
        max_blockers=MAX_BLOCKERS,
        priority_titles=PRIORITY_TITLES,
        bulk_modes=MODES,
        # Aufgaben aus Abläufen: Name der Art für „Herkunft“.
        auto_titles=KIND_TITLES,
        recurrence_titles=RECURRENCE_TITLES,
        nth_titles=NTH,
        weekday_titles=WEEKDAYS,
        max_offset=MAX_OFFSET_DAYS,
        tenant_choices=tenant_choices or (lambda: []),
        notify_on=notifications_on,
        archive_days=ARCHIVE_DAYS,
        progress_choices=PROGRESS_CHOICES,
    )
    templates.env.filters["day"] = lambda value: value.strftime("%d.%m.%Y") if value else ""
    templates.env.filters["initials"] = initials
    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")
    install_security(app, PREFIX, _MAX_BODY_BYTES)

    app_titles = {target.id: target.title for target in settings.apps}
    flash = flash_messages(TicketDigits(*settings.tasks_ticket_digits))

    def allowed(session: Session | None) -> Callable[[str], bool]:
        """Für ``#``-Verweise: Anwendungen, die eingeschaltet sind und die der Benutzer öffnen
        darf. Die Rolle hier ist die in Aufgaben; ``can_use`` fragt je Anwendung."""
        if session is None:
            return lambda app_id: False
        user = session.user
        return lambda app_id: settings.is_enabled(app_id) and user.can_use(app_id)

    def here(request: Request) -> str:
        """Diese Seite als Rücksprung, ohne die Meldung ``msg``."""
        query = [(k, v) for k, v in request.query_params.multi_items() if k != "msg"]
        return request.url.path + ("?" + urlencode(query) if query else "")

    def target_missing(user: object) -> bool:
        """Kein eingeschaltetes Standardziel unter Mein Konto → Benachrichtigungen: Dann
        sperrt jede Seite der Anwendung mit einem Pop-up (``_target_gate.html``). Nicht, wenn
        Monitoring aus ist; dann gibt es die persönlichen Ziele nicht."""
        user_id = getattr(user, "id", None)
        return notifications_on and user_id is not None and user_id not in targets()

    # Für Seiten, die nicht über ``render`` entstehen (Fehlerseite, ``ui.kit``).
    templates.env.globals["target_missing_for"] = target_missing

    def render(
        request: Request,
        name: str,
        session: Session | None,
        *,
        status_code: int = 200,
        **context: object,
    ) -> Response:
        # Ohne Standardziel oder mit beiden Schaltern aus: „erhält keine Benachrichtigung“.
        with_target = targets() if notifications_on else set()
        channels = with_target - prefs.silenced()
        # Namen der #-Verweise nur für Anwendungen, die dieser Benutzer öffnen darf; ein Eintrag
        # eines fremden Sachgebiets bleibt durch die Einschränkung der Verbindung Text.
        may_open = allowed(session)
        names = RefNames(database, may_open)
        # Namen und Sperre der verantwortlichen Personen und der Mitwirkenden.
        folk = {person.id: person for person in people()}

        def contributors_of(task: Task) -> list[Person]:
            found = [folk[uid] for uid in task.contributor_ids if uid in folk]
            return sorted(found, key=lambda person: person.label.casefold())

        return templates.TemplateResponse(
            request,
            name,
            {
                **page_context(request, session, flash),
                "channels": channels,
                # Seit 3.51.0: Wer ein Sachgebiet leitet, legt dort Aufgaben an.
                "may_create": bool(session and session.user.lead_teams),
                "with_target": with_target,
                "target_missing": bool(
                    notifications_on and session and session.user.id not in with_target
                ),
                "here": here(request),
                "today": today(),
                "folk": folk,
                "contributors_of": contributors_of,
                "ref_html": names.html,
                "ref_plain": names.plain,
                "comment_html": lambda comment: mentions.html(comment, folk, names.html),
                "ref_targets": [
                    (target.prefix, target.label, app_titles.get(target.app, target.app))
                    for target in targets_for(may_open)
                ],
                **context,
            },
            status_code=status_code,
        )

    install_error_page(app, templates)

    def note(request: Request, session: Session, action: str, target: str = "") -> None:
        logger.info("%s: %s von %s", action, target, session.user.username)
        audit_note(request, audit, session.user.username, action, target=target)

    def load(task_id: int) -> Task:
        task = repository.get(task_id)
        if task is None:
            raise StarletteHTTPException(status_code=404)
        return task

    def now() -> datetime:
        return utc_now()

    def today() -> date:
        return utc_now().astimezone(zone).date()

    def people() -> list[Person]:
        return repository.people(TASKS_APP)

    def visible_teams() -> list[str]:
        found: dict[str, str] = {}
        for team in [*repository.teams(), *teams_of()]:
            clean = " ".join(team.split())
            if clean and teamscope.allows(clean):
                found.setdefault(clean.casefold(), clean)
        scope = teamscope.current()
        for team in scope.teams if scope is not None else ():
            found.setdefault(team.casefold(), team)
        return sorted(found.values(), key=str.casefold)

    def announce(
        task_id: int, before: int | None, session: Session, added: Sequence[int] = ()
    ) -> BackgroundTask | None:
        """Sofortnachrichten, wenn jemand anderes die verantwortliche Person gesetzt oder
        Mitwirkende (``added``) eingetragen hat; laufen nach der Antwort."""
        if notifier is None:
            return None
        task = repository.get(task_id)
        if task is None:
            return None
        me, actor = session.user.id, session.user.label
        messages: list[tuple[int, Message]] = []
        if task.assignee_id is not None and task.assignee_id not in (before, me):
            messages.append((task.assignee_id, notifier.assignment_message(task, actor)))
        for user_id in added:
            if user_id != me and user_id in task.contributor_ids:
                messages.append((user_id, notifier.contributor_message(task, user_id, actor)))
        return BackgroundTask(notifier.deliver_all, messages) if messages else None

    def announce_many(
        task_ids: Sequence[int], assignee: int, session: Session
    ) -> BackgroundTask | None:
        tasks = [task for task in map(repository.get, task_ids) if task is not None]
        if notifier is None or not tasks or assignee == session.user.id:
            return None
        message = notifier.assignments_message(tasks, assignee, session.user.label)
        return BackgroundTask(notifier.deliver_all, [(assignee, message)])

    def announce_mentions(
        task: Task, session: Session, mentioned: Sequence[int]
    ) -> tuple[BackgroundTask | None, bool]:
        others = [uid for uid in dict.fromkeys(mentioned) if uid != session.user.id]
        if notifier is None or not others:
            return None, False
        reached = [uid for uid in others if notifier.reaches(uid)]
        messages = [
            (uid, notifier.mention_message(task, uid, session.user.label)) for uid in reached
        ]
        background = BackgroundTask(notifier.deliver_all, messages) if messages else None
        return background, len(reached) < len(others)

    ctx = TasksContext(
        settings=settings,
        repository=repository,
        presets=PresetRepository(database),
        render=render,
        note=note,
        load=load,
        now=now,
        today=today,
        people=people,
        visible_teams=visible_teams,
        announce=announce,
        announce_many=announce_many,
        announce_mentions=announce_mentions,
        database=database,
        allowed=allowed,
        options=OptionStore(database),
        own_tickets=own_ticket_source,
        tickets_of=tickets_of,
        ticket_url=ticket_url,
        ticket_facts=ticket_facts,
    )
    # Seit 3.59.0: Punkte, die an Tickets gebunden sind, alle fünf Minuten abgleichen.
    app.state.ticket_sync = (
        TicketSync(repository, ticket_facts, now, today) if ticket_facts is not None else None
    )
    # Feste Pfade vor den Pfaden mit Nummer.
    app.include_router(lists.create_router(ctx))
    app.include_router(teamlist.create_router(ctx))
    app.include_router(own_tickets.create_router(ctx))
    app.include_router(planning.create_router(ctx))
    app.include_router(presets.create_router(ctx))
    app.include_router(preset_task.create_router(ctx))
    app.include_router(pages.create_router(ctx))
    app.include_router(actions.create_router(ctx))
    return app
