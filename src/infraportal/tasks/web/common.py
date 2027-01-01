"""Aufgaben: Konstanten und Hilfsfunktionen der Oberfläche."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi import Request
from fastapi.responses import RedirectResponse, Response
from starlette.background import BackgroundTask

from ...audit import Pending
from ...config import TASKS_APP
from ...repository import Session
from ...team_term import Titles
from ...ui import kit
from ..models import Task, TicketDigits

logger = logging.getLogger("infraportal.tasks.web")


@contextmanager
def recorded(
    note: Callable[[Request, Session, str, str], None],
    request: Request,
    session: Session,
    action: str,
    target: str,
) -> Iterator[Pending]:
    """Seit 3.71.0: ``ui.kit.recorded``, der Eintrag in der Transaktion der
    Aktion im Block. Die Logzeile, die sonst ``note`` (app.py) schreibt, kommt danach hier,
    über denselben Logger."""
    with kit.recorded(note, request, session, action, target) as entry:
        yield entry
    if entry.written:
        logger.info("%s: %s von %s", action, entry.target, session.user.username)


PREFIX = f"/{TASKS_APP}"
_PACKAGE_DIR = Path(__file__).parent.parent
_MAX_BODY_BYTES = 32 * 1024

ARCHIVE_PAGE_SIZE = 50

VIEW_ROWS = "zeilen"
VIEW_KANBAN = "kanban"
VIEW_LIST = "liste"
"""„Meine Aufgaben“ als Liste nach Fälligkeit (Vorgabe); seit 3.63.0 auch als Kanban."""

_FLASH = {
    "added": ("success", "Die Aufgabe wurde angelegt."),
    "saved": ("success", "Gespeichert."),
    "status": ("success", "Der Status wurde geändert."),
    "recurred": (
        "success",
        "Erledigt. Die Folgeaufgabe mit der nächsten Fälligkeit ist angelegt.",
    ),
    "recurrence_stopped": (
        "success",
        "Die Wiederholung ist beendet. Beim Erledigen entsteht keine Folgeaufgabe mehr.",
    ),
    "bulk_saved": ("success", "Sammeländerung gespeichert."),
    "assigned": ("success", "Die verantwortliche Person wurde geändert."),
    "progress": ("success", "Der Fortschritt wurde gespeichert."),
    "progress_locked": (
        "error",
        "Nicht gespeichert: Der Fortschritt ergibt sich aus der Checkliste der Aufgabe.",
    ),
    "progress_done": ("error", "Nicht gespeichert: Eine erledigte Aufgabe zählt als 100 %."),
    "contributor_added": ("success", "Die Person wirkt jetzt an der Aufgabe mit."),
    "contributor_removed": ("success", "Die Person wirkt nicht mehr an der Aufgabe mit."),
    "contributor_same": ("info", "Die Person wirkt schon mit oder ist verantwortlich."),
    "deleted": ("success", "Die Aufgabe wurde gelöscht."),
    "item_added": ("success", "Der Punkt wurde hinzugefügt."),
    "item_deleted": ("success", "Der Punkt wurde gelöscht."),
    # Seit 4.14.0: Text eines Punkts ändern.
    "item_saved": ("success", "Der Punkt wurde geändert."),
    "item_same": ("info", "Der Punkt ist unverändert."),
    "comment_added": ("success", "Der Kommentar wurde gespeichert."),
    "comment_silent": (
        "warning",
        "Der Kommentar wurde gespeichert. Mindestens eine erwähnte Person erhält keine"
        " Benachrichtigung.",
    ),
    "comment_deleted": ("success", "Der Kommentar wurde gelöscht."),
    "ticket": ("success", "Das Ticket ist angelegt und an der Aufgabe vermerkt."),
    "ticket_noted": ("success", "Das Ticket ist an der Aufgabe vermerkt."),
    "ticket_noted_full": (
        "warning",
        "Das Ticket ist vermerkt, aber nicht als Punkt: Die Checkliste ist voll.",
    ),
    "after_saved": ("success", "Gespeichert: was nach den Tickets geschieht."),
    "ticket_removed": (
        "success",
        "Der Vermerk wurde entfernt. Das Ticket selbst bleibt, wie es ist.",
    ),
    "ticket_same": ("info", "Dieses Ticket steht schon an der Aufgabe."),
    "limit": ("error", "Nicht gespeichert: Die Aufgabe hat schon die größte erlaubte Zahl."),
    # Seit 3.65.0: blockiert.
    "blocked": ("success", "Die Aufgabe ist als blockiert markiert."),
    "unblocked": ("success", "Die Blockade ist aufgehoben."),
    "blocked_reason": ("error", "Nicht gespeichert: Bitte den Grund der Blockade angeben."),
    "blocked_state": (
        "error",
        "Nicht gespeichert: Eine erledigte Aufgabe lässt sich nicht blockieren.",
    ),
    "blocked_long": ("error", "Nicht gespeichert: Der Grund hat höchstens 300 Zeichen."),
    "blocked_many": ("error", "Nicht gespeichert: Höchstens 10 Aufgaben, von denen sie abhängt."),
    "blocked_self": ("error", "Nicht gespeichert: Eine Aufgabe hängt nicht von sich selbst ab."),
    "blocked_missing": (
        "error",
        "Nicht gespeichert: Eine der Aufgaben gibt es nicht, oder du darfst sie nicht sehen.",
    ),
    "blocked_done": ("error", "Nicht gespeichert: Eine der Aufgaben ist schon erledigt."),
    "blocked_ticket": (
        "error",
        "Nicht gespeichert: Beim Ticket nur die Nummer aus Azure DevOps angeben, z. B. 123456.",
    ),
    "blocked_ring": (
        "error",
        "Nicht gespeichert: Eine der Aufgaben hängt selbst von dieser ab (Ring).",
    ),
    # Seit 3.63.0: Vorlagen für Aufgaben und Checklisten.
    "preset_saved": ("success", "Die Vorlage wurde gespeichert."),
    "preset_deleted": ("success", "Die Vorlage wurde gelöscht."),
    "preset_inserted": ("success", "Die Punkte der Vorlage wurden in die Checkliste eingefügt."),
    "preset_limit": (
        "error",
        "Nicht eingefügt: Mit den Punkten der Vorlage hätte die Checkliste mehr als 50 Punkte.",
    ),
    "preset_missing": ("error", "Nicht eingefügt: Bitte eine Vorlage aus der Liste wählen."),
    "added_preset": (
        "success",
        "Die Aufgabe wurde angelegt, mit der Checkliste aus der Vorlage.",
    ),
    "empty": ("error", "Nicht gespeichert: Der Text war leer oder zu lang."),
}


def flash_messages(digits: TicketDigits) -> dict[str, tuple[str, str]]:
    """Alle Meldungen; die zur Ticketnummer folgt der Einstellung."""
    text = f"Nicht vermerkt: Die Ticketnummer hat {digits.text} und beginnt nicht mit 0."
    return {**_FLASH, "ticket_invalid": ("error", text)}


FIELD_TITLES = Titles(
    {
        "title": "Titel",
        "description": "Beschreibung",
        "team": "{TERM.one}",
        "assignee": "Verantwortlich",
        "contributors": "Mitwirkende",
        "status": "Status",
        "waiting_for": "Wartet auf",
        "due_on": "Fällig am",
        "priority": "Priorität",
        "tenants": "Mandant",
        "recurrence": "Wiederholung",
    }
)

PRESET_TITLES = Titles(
    {
        "name": "Name der Vorlage",
        "team": "{TERM.one}",
        "title": "Titel",
        "description": "Beschreibung",
        "tenants": "Mandant",
        "recurrence": "Wiederholung",
        "due_days": "Fällig in Tagen",
        "checklist": "Checkliste",
        "items": "Punkte",
    }
)


def initials(label: str) -> str:
    """Kürzel einer Person für die Karte: „Anna Beispiel“ → AB, ein Wort → die ersten zwei
    Buchstaben. Der volle Name steht immer daneben (title und Text für Bildschirmleser)."""
    words = [word for word in label.replace(".", " ").replace("_", " ").split() if word]
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[-1][0]).upper()


def digits(raw: str) -> int | None:
    """Kennung aus einem Formular: nur Ziffern, höchstens 9 Stellen, sonst wie „fehlt“."""
    value = raw.strip()
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 9 else None


def shortened(text: str, limit: int = 60) -> str:
    """Text für das Änderungsprotokoll: höchstens ``limit`` Zeichen, gekürzt mit „…“."""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def back_target(raw: str, fallback: str) -> str:
    """Rücksprung nach einer Aktion: nur Seiten dieser Anwendung, sonst ``fallback``."""
    target = raw.strip()
    if (
        target.startswith(PREFIX + "/")
        and "//" not in target
        and "\\" not in target
        and all(ch.isprintable() for ch in target)
        and len(target) <= 300
    ):
        return target
    return fallback


TAB_DETAILS = "angaben"
"""Reiter der Seite einer Aufgabe mit Mitwirkenden, Wiederholung und „Blockiert“."""
TAB_LINKS = "verweise"
"""Reiter der Seite einer Aufgabe mit Tickets und Verweisen."""


def task_page(task_id: int, tab: str = "") -> str:
    """Seite einer Aufgabe, auf Wunsch mit dem Reiter, der vorn stehen soll (``?tab=``).

    Weiterleitungen nach dem Speichern tragen kein Sprungziel: Die Seite bleibt oben, wo
    die Meldung steht. Den Reiter des Formulars nennt ``tab``; die Vorlage nimmt nur
    Kennungen an, die es auf der Seite gibt, sonst steht der erste vorn.
    """
    return f"{PREFIX}/{task_id}" + (f"?tab={tab}" if tab else "")


def with_message(target: str, message: str) -> str:
    """``msg`` an eine Adresse hängen; ein Sprungziel (#...) bleibt am Ende."""
    path, hash_sign, fragment = target.partition("#")
    joiner = "&" if "?" in path else "?"
    return f"{path}{joiner}msg={message}{hash_sign}{fragment}"


def done(
    task: Task,
    raw_back: str,
    message: str,
    tab: str = "",
    background: BackgroundTask | None = None,
) -> Response:
    """Zurück zur Aufgabe, mit Meldung und dem Reiter des Formulars vorn (kein Sprungziel)."""
    target = back_target(raw_back, task_page(task.id, tab))
    return RedirectResponse(with_message(target, message), status_code=303, background=background)
