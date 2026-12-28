"""Aufgaben nach dem Löschen eines Eintrags (seit 3.65.0): die Umsetzung zu ``followups.py``.

Die Anwendungen dürfen Aufgaben und Dokumentation nicht importieren (``pyproject.toml``, Vertrag
„anwendungen“); dieses Modul der Oberfläche verbindet sie. Gesucht und angelegt wird ohne die
Einschränkung nach Sachgebiet: Ein Dokument eines anderen Sachgebiets, das auf den gelöschten
Server verweist, braucht seine Aufgabe auch dann, wenn die Person, die löscht, es nicht sieht.

Angelegt wird über ``tasks/automatic.py``: Verantwortlich wird nur, wer im Sachgebiet der Aufgabe
wählbar ist (dieselbe Regel wie im Formular), und jede Aufgabe steht im Änderungsprotokoll.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from fastapi import Request
from starlette.background import BackgroundTask

from .. import teamscope
from ..audit import AuditLog
from ..audit import note as audit_note
from ..config import DOCS_APP
from ..db import Database, utc_now
from ..docs.repository import DocRepository
from ..followups import Gone, Preview, Referrer
from ..scope import SESSION_SCOPE_KEY
from ..tasklinks import Ref, RefNames, mention_refs
from ..tasks.automatic import Audit, create_task, people_by_id, selectable
from ..tasks.models import MAX_ITEM, MAX_ITEMS, MAX_TITLE, TaskInput
from ..tasks.notify import Message, TaskNotifier
from ..tasks.repository import TaskRepository
from ..team_term import TERM

logger = logging.getLogger(__name__)

DOCS_ACTOR = "Dokumentation"
"""Wer im Verlauf steht, wenn der Lauf der Dokumentation die Aufgaben anlegt."""

_TEAM_SQL = {
    "systems": "SELECT team FROM servers WHERE system_id = ? AND team <> '' LIMIT 1",
    "firewall/servers": "SELECT team FROM servers WHERE id = ?",
    "firewall/rules": "SELECT s.team FROM firewall_rules f JOIN servers s ON s.id = f.server_id"
    " WHERE f.id = ?",
    "certmanager/certificates": "SELECT team FROM certificates WHERE id = ?",
    "licenses/licenses": "SELECT team FROM licenses WHERE id = ?",
    "licenses/pools": "SELECT team FROM license_pools WHERE id = ?",
    "licenses/credentials": "SELECT team FROM credentials WHERE id = ?",
    "software/products": "SELECT team FROM software_products WHERE id = ?",
    "git/mr": "SELECT r.team FROM git_merge_requests m JOIN git_repos r ON r.id = m.repo_id"
    " WHERE m.id = ?",
}
"""Sachgebiet des Eintrags, dem eine Notiz gehört (``tasklinks.SOURCES``): Eine Aufgabe braucht
eins, und die Notiz gehört in dessen Sachgebiet."""


@dataclass
class _Hit:
    """Ein Dokument oder eine Notiz, die auf gelöschte Einträge verweist."""

    targets: set[Ref] = field(default_factory=set)
    owner_id: int | None = None
    """Zuständige Person des Dokuments; Notizen haben keine."""
    team: str = ""


@dataclass
class _Group:
    """Die Punkte der Aufgabe einer Person."""

    team: str
    items: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Actor:
    id: int | None
    """None beim Lauf der Dokumentation."""
    name: str
    username: str
    team: str
    """Sachgebiet ihrer Aufgabe, wenn kein Dokument eins vorgibt."""


class DeletionFollowups:
    """``followups.Followups`` mit den Anwendungen Aufgaben und Dokumentation.

    ``notifier`` setzt ``web/apps.py``, sobald die Anwendung Aufgaben angelegt ist (sie bringt
    den Versand mit); ohne bleibt es bei Aufgaben und Kommentaren."""

    def __init__(
        self,
        database: Database,
        tasks: TaskRepository | None,
        docs: DocRepository | None,
        enabled: Callable[[str], bool],
        zone: ZoneInfo,
        audit: AuditLog | None = None,
    ) -> None:
        self._db = database
        self._tasks = tasks
        self._docs = docs
        self._enabled = enabled
        self._zone = zone
        self._audit = audit
        self.notifier: TaskNotifier | None = None

    # --- Suchen -------------------------------------------------------------------------------

    def _hits(self, gone: Sequence[Gone]) -> dict[Ref, _Hit]:
        """Was auf die Einträge verweist: Dokumente zuerst, dann Notizen anderer Anwendungen,
        ohne die gelöschten Einträge selbst."""
        removed = {Ref(item.prefix, item.id) for item in gone}
        found: dict[Ref, _Hit] = {}
        with teamscope.unrestricted():
            if self._docs is not None and self._enabled(DOCS_APP):
                for target in removed:
                    for doc in self._docs.referring(target.prefix, target.id):
                        ref = Ref("docs", doc.id)
                        if ref not in removed:
                            hit = found.setdefault(ref, _Hit(owner_id=doc.owner_id, team=doc.team))
                            hit.targets.add(target)
            for target in removed:
                for ref in mention_refs(self._db, [(target.prefix, target.id)], self._enabled):
                    if ref not in removed:
                        found.setdefault(ref, _Hit(team=self._team_of(ref))).targets.add(target)
        return found

    def _team_of(self, ref: Ref) -> str:
        sql = _TEAM_SQL.get(ref.prefix)
        if sql is None:
            return ""
        with self._db.connect() as conn:
            row = conn.execute(sql, (ref.id,)).fetchone()
        return str(row[0] or "") if row else ""

    def _open_tasks(self, gone: Sequence[Gone]) -> list[int]:
        if self._tasks is None:
            return []
        with teamscope.unrestricted():
            return [
                task.id
                for task in self._tasks.referring([(item.prefix, item.id) for item in gone])
                if not task.is_done
            ]

    def preview(self, request: Request, gone: Sequence[Gone]) -> Preview | None:
        session = request.scope.get(SESSION_SCOPE_KEY)
        if session is None or not gone:
            return None
        found = self._hits(gone)
        tasks = self._open_tasks(gone)
        if not found and not tasks:
            return None
        user = session.user
        # Namen nach den Rechten und dem Sachgebiet der Person, die löscht.
        known = RefNames(self._db, lambda app: self._enabled(app) and user.can_use(app)).lookup(
            found
        )
        shown = tuple(
            Referrer(known[ref].label, known[ref].name, known[ref].href)
            for ref in found
            if ref in known
        )
        return Preview(shown, len(found) - len(shown), len(tasks), self._tasks is not None)

    # --- Anlegen ------------------------------------------------------------------------------

    def after_delete(self, request: Request, gone: Sequence[Gone]) -> BackgroundTask | None:
        session = request.scope.get(SESSION_SCOPE_KEY)
        if session is None or self._tasks is None or not gone:
            return None
        user = session.user
        own = tuple(user.teams or ())
        actor = _Actor(user.id, user.label, user.username, gone[0].team or (own[0] if own else ""))

        def note(action: str, target: str) -> None:
            audit_note(request, self._audit, user.username, action, target=target)

        _, messages = self._create(gone, actor, note, fallback=user.id)
        if not messages or self.notifier is None:
            return None
        return BackgroundTask(self.notifier.deliver_all, messages)

    def after_missing(self, gone: Gone, owner_id: int | None) -> int:
        if self._tasks is None:
            return 0
        actor = _Actor(None, DOCS_ACTOR, DOCS_ACTOR, gone.team)
        audit = self._audit

        def note(action: str, target: str) -> None:
            if audit is not None:
                audit.record(DOCS_ACTOR, "", action, target=target)

        made, messages = self._create([gone], actor, note, fallback=owner_id, missing=True)
        if self.notifier is not None and messages:
            try:
                self.notifier.deliver_all(messages)
            except Exception as exc:  # Die Aufgaben stehen; nur die Nachricht fehlt.
                logger.warning("Folgeaufgaben: Nachricht (%s)", type(exc).__name__)
        return len(made)

    def _create(
        self,
        gone: Sequence[Gone],
        actor: _Actor,
        note: Audit,
        *,
        fallback: int | None,
        missing: bool = False,
    ) -> tuple[list[int], list[tuple[int, Message]]]:
        """Legt je zuständige Person eine Aufgabe an und kommentiert die offenen Aufgaben, die
        auf die Einträge verweisen. Liefert die Nachrichten an alle zuständigen Personen außer
        der, die gelöscht hat, und die Nummern der neuen Aufgaben.

        Zuständig ist die Person des Dokuments, sonst ``fallback``, jeweils nur, wenn sie im
        Sachgebiet des Verweises wählbar ist. Sonst bleibt die Aufgabe ohne verantwortliche
        Person, beim Lauf der Dokumentation im Sachgebiet des fehlenden Dokuments (bis 4.11.0
        legte er dann keine an)."""
        tasks = self._tasks
        if tasks is None:
            return [], []
        now = utc_now()
        found = self._hits(gone)
        messages: list[tuple[int, Message]] = []
        made: list[int] = []
        with teamscope.unrestricted():
            people = people_by_id(tasks)
            known = RefNames(self._db, self._enabled).lookup(found)

            # Letzter Ersatz für das Sachgebiet: das erste, dem die löschende Person angehört.
            member = people.get(actor.id) if actor.id is not None else None
            spare = actor.team or (member.teams[0] if member and member.teams else "")
            groups: dict[int | None, _Group] = {}
            for ref, hit in found.items():
                team = hit.team or spare
                owner = selectable(people, hit.owner_id, team) or selectable(people, fallback, team)
                if owner is None and missing:
                    team = spare or team
                group = groups.setdefault(owner, _Group(team))
                group.team = group.team or hit.team
                shown = known.get(ref)
                # Die Checkliste zeigt Verweise nicht als Link: Art und Name stehen dabei.
                what = f"{shown.label} „{shown.name}“ ({ref.token})" if shown else ref.token
                about = ", ".join(
                    sorted(item.title for item in gone if Ref(item.prefix, item.id) in hit.targets)
                )
                group.items.append(f"{what}: Verweis auf {about} anpassen"[:MAX_ITEM])

            head = gone[0]
            if missing:
                cause = f"Dokument {head.name} fehlt"
                happened = (
                    f"Die Datei des Dokuments „{head.name}“ fehlt seit über einer Woche auf der"
                    " Freigabe."
                )
            else:
                day = now.astimezone(self._zone).strftime("%d.%m.%Y")
                cause = f"{head.title} gelöscht"
                happened = f"{head.label} „{head.name}“ wurde am {day} von {actor.name} gelöscht."
                if len(gone) > 1:
                    happened += f" Mit gelöscht: {len(gone) - 1} weitere Einträge."
            title = f"{cause}: Verweise prüfen"
            for owner, group in groups.items():
                group.items.sort(key=str.casefold)
                if not group.team:
                    # Eine Aufgabe braucht ein Sachgebiet; die Verweise zeigt weiter die Seite.
                    logger.warning(f"Folgeaufgaben: kein {TERM.one} für %s", head.token)
                    continue
                items = group.items[:MAX_ITEMS]
                rest = len(group.items) - len(items)
                description = (
                    happened
                    + "\n\nDie Punkte unten verweisen noch darauf. Den Verweis jeweils anpassen"
                    " oder entfernen und den Punkt abhaken."
                    + (f"\n\nNicht in der Liste: {rest} weitere Verweise." if rest else "")
                )
                task_id = create_task(
                    tasks,
                    TaskInput(
                        title=title[:MAX_TITLE],
                        team=group.team,
                        description=description,
                        assignee_id=owner,
                    ),
                    actor=actor.username,
                    actor_id=actor.id,
                    now=now,
                    items=items,
                    origin=cause,
                    audit=note,
                    people=people,
                )
                made.append(task_id)
                if owner is not None and owner != actor.id and self.notifier is not None:
                    task = tasks.get(task_id)
                    if task is not None:
                        messages.append((owner, self.notifier.assignment_message(task, actor.name)))
            comment = happened + " Der Verweis darauf in dieser Aufgabe führt nicht mehr weiter."
            for task_id in self._open_tasks(gone):
                tasks.note_portal(task_id, comment, now=now)
        return made, messages
