"""Je Abruf: Bestand je Status, Abschlüsse, Durchlaufzeit und Alter der offenen Tickets.

Den Abschluss eines Tickets liest nur eine Abfrage: Aus ihr kommen „abgeschlossen je Tag“ und die
Durchlaufzeit. Was vor dem ersten Abruf abgeschlossen wurde, holen die folgenden Abrufe Monat für
Monat nach, je Abruf höchstens ``BACKFILL_QUERIES`` Abfragen und rund ``BACKFILL_TICKETS`` Tickets.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta, tzinfo

from ..integrations.azuredevops.client import AzureDevOpsError
from .config import BoardSettings
from .leadtime import LeadRepository, first_month
from .states import (
    CHANGED_FIELD,
    STATE_CHANGE_FIELD,
    StateClient,
    StateCount,
    StateRepository,
    closed_tickets,
    count_states,
    done_per_day,
    open_ages,
    project_states,
)

BACKFILL_DAYS = 31
BACKFILL_QUERIES = 60
BACKFILL_TICKETS = 5000


def collect(
    client: StateClient,
    repository: StateRepository,
    leads: LeadRepository,
    projects: list[str],
    settings: BoardSettings,
    known_fields: set[str],
    today: date,
    zone: tzinfo,
    note: Callable[[str], None],
) -> int:
    """Zählt je Projekt und hält den Tag fest; liefert die Zahl der gezählten Projekte. Scheitert
    ein Projekt, bleibt sein alter Stand, und ``note`` bekommt den Grund."""
    exact = STATE_CHANGE_FIELD in known_fields
    date_field = STATE_CHANGE_FIELD if exact else CHANGED_FIELD
    basis = "|".join([date_field, *sorted(name.casefold() for name in settings.excluded_types)])
    leads.prune(projects, today)
    counts: list[StateCount] = []
    states: dict[str, dict[str, str]] = {}
    for project in projects:
        back = leads.recent_days(project, basis, today)
        try:
            known = project_states(client, project, settings)
            found = count_states(client, project, known, settings)
            closed = closed_tickets(client, project, known, settings, date_field, zone, back=back)
        except AzureDevOpsError as exc:
            note(f"Status von {project} nicht lesbar ({exc})")
            continue
        counts.extend(found)
        states[project] = known
        repository.record_done(project, done_per_day(closed, today, back), exact)
        leads.record(
            project,
            closed,
            since=today - timedelta(days=back),
            today=today,
            basis=basis,
            exact=exact,
            recent=True,
        )
        try:
            leads.record_ages(project, open_ages(client, project, known, settings))
        except AzureDevOpsError as exc:
            note(f"Alter der offenen Tickets von {project} nicht lesbar ({exc})")
    repository.record(today, counts, list(states))
    _backfill(client, leads, states, settings, date_field, today, zone, note)
    return len(states)


def _backfill(
    client: StateClient,
    leads: LeadRepository,
    states: dict[str, dict[str, str]],
    settings: BoardSettings,
    date_field: str,
    today: date,
    zone: tzinfo,
    note: Callable[[str], None],
) -> None:
    """Holt ältere Abschlüsse nach, das am wenigsten weit gelesene Projekt zuerst."""
    first = first_month(today)
    waiting = set(states)
    read = 0
    for _ in range(BACKFILL_QUERIES):
        spans = leads.spans()
        waiting = {project for project in waiting if spans[project].oldest > first}
        if not waiting or read >= BACKFILL_TICKETS:
            return
        project = max(waiting, key=lambda name: (spans[name].oldest, name))
        span = spans[project]
        since = max(first, span.oldest - timedelta(days=BACKFILL_DAYS))
        try:
            closed = closed_tickets(
                client,
                project,
                states[project],
                settings,
                date_field,
                zone,
                back=(today - since).days,
                # Der Randtag noch einmal: Azure DevOps rechnet ihn in seiner eigenen Zeitzone.
                until=(today - span.oldest).days - 1,
            )
        except AzureDevOpsError as exc:
            note(f"Ältere Abschlüsse von {project} nicht lesbar ({exc})")
            waiting.discard(project)
            continue
        read += len(closed)
        leads.record(
            project,
            closed,
            since=since,
            today=today,
            basis=span.basis,
            exact=span.exact,
            recent=False,
        )
