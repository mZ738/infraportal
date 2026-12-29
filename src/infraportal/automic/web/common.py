"""Automic: Konstanten und Hilfsfunktionen der Oberfläche."""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path

from ... import teamscope
from ...config import AUTOMIC_APP
from ..config import AutomicSettings

logger = logging.getLogger("infraportal.automic.web")
PREFIX = f"/{AUTOMIC_APP}"
_PACKAGE_DIR = Path(__file__).parent.parent
_MAX_BODY_BYTES = 128 * 1024
"""Reicht für 100 angehakte Jobs mit langen Namen (jobs.py)."""
PAGE_SIZE = 100
TYPES_ALL = "alle"
_FLASH = {
    "fetch_started": ("success", "Der Abruf läuft im Hintergrund."),
    "fetch_busy": ("info", "Es läuft schon ein Abruf."),
    "off": (
        "error",
        "Die Anbindung an Automic ist nicht eingerichtet (Verwaltung → Anbindungen).",
    ),
    "not_startable": ("error", "Dieses Objekt steht nicht in der Freigabeliste."),
    "confirm": ("error", "Bitte den Start bestätigen."),
    "description_saved": ("success", "Die Beschreibung ist gespeichert."),
    "cleared": (
        "success",
        "Als geklärt markiert. Die Meldung endet mit der nächsten Auswertung; der nächste"
        " Fehllauf des Objekts meldet sich wieder.",
    ),
    "reopened": ("success", "Wieder geöffnet. Der Fehllauf meldet sich wieder."),
    "job_deleted": (
        "success",
        "Der Job ist gelöscht, seine Alarme sind aus der Alarmliste verschwunden.",
    ),
    "jobs_deleted": (
        "success",
        "Die Jobs sind gelöscht, ihre Alarme sind aus der Alarmliste verschwunden.",
    ),
    "job_none": ("info", "Bitte mindestens einen Job auswählen."),
    "job_many": ("error", "Höchstens 100 Jobs auf einmal."),
    "job_gone": ("info", "Diesen Job gibt es im Portal nicht (mehr)."),
    "cancelled": (
        "success",
        "Automic hat den Abbruch angenommen. Der Zustand steht nach dem nächsten Abruf hier.",
    ),
    "restarted": (
        "success",
        "Automic hat den Neustart angenommen. Der neue Lauf erscheint nach dem nächsten Abruf.",
    ),
    "not_allowed": (
        "error",
        "Das geht für diesen Lauf nicht: Abbrechen nur, solange er läuft, Neustart nur, wenn er"
        " beendet ist (Stand des letzten Abrufs).",
    ),
    "nothing": (
        "info",
        "Für dieses Objekt gibt es keinen beendeten Fehllauf zu klären. Ein blockierter Lauf"
        " endet erst, wenn er in Automic fortgesetzt oder abgebrochen wird.",
    ),
}


def startable_for_request(config: AutomicSettings) -> tuple[str, ...]:
    """Seit 4.7.0: die Freigabeliste, wie die laufende Anfrage sie sehen und starten darf.

    Ein auf Sachgebiete Eingeschränkter bekommt nur Objekte, deren Name nach
    ``AUTOMIC_TEAM_RULES`` zu einem seiner Sachgebiete gehört; ein Objekt ohne passende Regel
    bleibt ihm verborgen, wie die Läufe (teamscope). Alle anderen bekommen die ganze Liste."""
    scope = teamscope.current()
    if scope is None:
        return config.startable
    return tuple(name for name in config.startable if scope.allows(config.team_of(name)))


def duration(value: timedelta | int | float | None) -> str:
    """Dauer lesbar: „45 s“, „12 min“, „3 h 05 min“, „2 Tage 4 h“."""
    if value is None:
        return "—"
    seconds = int(value.total_seconds() if isinstance(value, timedelta) else value)
    if seconds < 60:
        return f"{max(seconds, 0)} s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} h {rest:02d} min"
    days, hours = divmod(hours, 24)
    return f"{days} Tage {hours} h"
