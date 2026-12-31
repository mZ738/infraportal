"""Verbindet die Anwendung Dokumentation mit Aufgaben und Monitoring (seit 3.52.0).

Die Anwendungen dürfen einander nicht importieren (``pyproject.toml``, Vertrag „anwendungen“).
Dieses Modul der Oberfläche legt für die Dokumentation die Aufgabe zur fälligen Prüfung an und
verschickt ihre Nachrichten über das Standardziel der Person, in der Form der Wochenübersicht.

Die Aufgabe entsteht über ``tasks/automatic.py``: Ist die zuständige Person des Dokuments in
dessen Sachgebiet nicht wählbar, bleibt die Aufgabe ohne verantwortliche Person, und das
Änderungsprotokoll nennt sie wie jede andere neue Aufgabe.
"""

from __future__ import annotations

from ..audit import AuditLog
from ..config import Settings
from ..db import utc_now
from ..docs.codewatch import CodeTask
from ..docs.notify import Send
from ..docs.review import ReviewTask
from ..notifications.digest import Sender
from ..notifications.store import UserReceiverStore
from ..tasks.automatic import create_task
from ..tasks.models import STATUS_DONE, TaskInput
from ..tasks.repository import TaskRepository
from .default_target import notice_sender

AREA = "dokumentation"
ACTOR = "Dokumentation"
MAX_TITLE = 150
MAX_FILES = 10
"""So viele geänderte Dateien nennt die Aufgabe; alle stehen am Dokument."""


class DocTaskBridge:
    """Aufgaben für die zuständige Person: Prüfung fällig, verlinkte Datei im Git geändert."""

    def __init__(self, tasks: TaskRepository, audit: AuditLog | None = None) -> None:
        self._tasks = tasks
        self._audit = audit

    def create(self, wanted: ReviewTask) -> int:
        day = wanted.due_on.strftime("%d.%m.%Y")
        return create_task(
            self._tasks,
            TaskInput(
                title=f"Dokument prüfen: {wanted.title}"[:MAX_TITLE],
                description=(
                    f"#docs/{wanted.doc_id} ist bis {day} zu prüfen: Stimmt der Inhalt noch?\n\n"
                    "Auf der Seite des Dokuments „Als geprüft bestätigen“ wählen. Das setzt die "
                    "nächste Frist und erledigt diese Aufgabe."
                ),
                team=wanted.team,
                assignee_id=wanted.owner_id,
                due_on=wanted.due_on,
                start_on=wanted.start_on,
            ),
            actor=ACTOR,
            now=utc_now(),
            origin=f"Dokument #docs/{wanted.doc_id} prüfen",
            audit=self._note,
        )

    def create_for_code(self, wanted: CodeTask) -> int:
        """Die Dateien stehen als Verweis im Text: Ihren Namen sieht nur, wer sie öffnen darf."""
        files = "\n".join(f"- {ref.token}" for ref in wanted.files[:MAX_FILES])
        more = len(wanted.files) - MAX_FILES
        if more > 0:
            files += f"\n- und {more} weitere, siehe Dokument"
        return create_task(
            self._tasks,
            TaskInput(
                title=f"Dokument prüfen, Git geändert: {wanted.title}"[:MAX_TITLE],
                description=(
                    f"#docs/{wanted.doc_id} verweist auf Dateien, die sich im Git geändert "
                    f"haben:\n\n{files}\n\nStimmt der Inhalt noch? Auf der Seite des Dokuments "
                    "„Als geprüft bestätigen“ wählen. Das erledigt diese Aufgabe."
                ),
                team=wanted.team,
                assignee_id=wanted.owner_id,
                due_on=wanted.due_on,
            ),
            actor=ACTOR,
            now=utc_now(),
            origin=f"Dokument #docs/{wanted.doc_id} prüfen, Datei im Git geändert",
            audit=self._note,
        )

    def is_open(self, task_id: int) -> bool:
        task = self._tasks.get(task_id)
        return task is not None and not task.is_done

    def _note(self, action: str, target: str) -> None:
        if self._audit is not None:
            self._audit.record(ACTOR, "", action, target=target)

    def finish(self, task_id: int, by: str) -> None:
        task = self._tasks.get(task_id)
        if task is not None and not task.is_done:
            self._tasks.set_status(task, STATUS_DONE, "", actor=by, now=utc_now())


def doc_sender(
    settings: Settings, user_receivers: UserReceiverStore, deliver: Sender | None = None
) -> Send:
    """Zustellen an das Standardziel; False, wenn die Person keins (eingeschaltet) hat."""
    return notice_sender(settings, user_receivers, deliver, area=AREA, title="Dokumentation")
