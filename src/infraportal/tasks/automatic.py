"""Aufgaben, die nicht aus dem Formular kommen: der gemeinsame Weg der Brücken.

Legt das Portal für eine andere Anwendung eine Aufgabe an (``web/doc_bridge.py`` zur fälligen
Prüfung eines Dokuments, ``web/followups.py`` nach dem Löschen), gilt dasselbe wie im Formular
und bei den Aufgaben aus Abläufen (``expiry.py``):

- **Zuweisung nur an wählbare Personen** (``Person.selectable_in``: angemeldet gewesen, nicht
  gesperrt, Zugang zur Anwendung Aufgaben, im Sachgebiet der Aufgabe). Sonst bleibt die Aufgabe
  ohne verantwortliche Person im Sachgebiet; der Verlauf der Aufgabe nennt den Grund.
- **Ein Eintrag im Änderungsprotokoll** mit derselben Aktion wie beim Anlegen im Formular. Das
  Ziel nennt Nummer, Sachgebiet und den Anlass (``automatisch: …``), wie bei den Abläufen.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime

from ..config import TASKS_APP
from ..team_term import TERM
from .models import FIELD_AUTO, Person, TaskInput
from .repository import TaskRepository

ACTION_CREATE = "Aufgabe anlegen"
"""Aktion im Änderungsprotokoll, wie im Formular (``web/pages.py``) und in ``expiry.py``."""

Audit = Callable[[str, str], None]
"""(Aktion, Ziel) ins Änderungsprotokoll; Akteur und Adresse kennt, wer aufruft."""


def people_by_id(tasks: TaskRepository) -> dict[int, Person]:
    return {person.id: person for person in tasks.people(TASKS_APP)}


def selectable(people: Mapping[int, Person], user_id: int | None, team: str) -> int | None:
    """``user_id``, wenn die Person im Sachgebiet wählbar ist, sonst None."""
    person = people.get(user_id) if user_id is not None else None
    return user_id if person is not None and person.selectable_in(team) else None


def create_task(
    tasks: TaskRepository,
    data: TaskInput,
    *,
    actor: str,
    now: datetime,
    origin: str,
    audit: Audit | None = None,
    people: Mapping[int, Person] | None = None,
    actor_id: int | None = None,
    today: date | None = None,
    items: Sequence[str] = (),
) -> int:
    """Legt die Aufgabe an und hält sie im Änderungsprotokoll fest; liefert ihre Nummer.

    ``origin`` ist der Anlass für das Ziel des Eintrags, z. B. „Dokument #docs/7 prüfen“.
    ``people`` spart das erneute Lesen, wenn die Brücke die Personen schon kennt."""
    wanted = data.assignee_id
    dropped = ""
    if wanted is not None:
        known = people if people is not None else people_by_id(tasks)
        if selectable(known, wanted, data.team) is None:
            person = known.get(wanted)
            who = person.label if person is not None else "Die vorgesehene Person"
            dropped = f"ohne verantwortliche Person: {who} ist im {TERM.one} nicht wählbar"
            data = replace(data, assignee_id=None)
    task_id = tasks.create(data, actor=actor, now=now, actor_id=actor_id, today=today, items=items)
    if dropped:
        with tasks._db.transaction() as conn:
            tasks._event(conn, task_id, now, actor, FIELD_AUTO, "", dropped)
    if audit is not None:
        audit(ACTION_CREATE, f"#{task_id} ({data.team}), automatisch: {origin}")
    return task_id
