"""Git: was die Module der Oberfläche teilen (Adressen, Grenzen, Meldungen)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, tzinfo
from urllib.parse import quote

from fastapi.responses import RedirectResponse, Response

from ...config import GIT_APP
from ..repository import RepoRow
from ..store import BRANCH

PREFIX = f"/{GIT_APP}"
MAX_COMMENT = 200
MAX_TEAM = 60
MAX_UPLOAD_FILES = 50
# Ganzer Ordner mit Unterordnern (seit 3.56.0). Die Größe deckt
# weiter GIT_MAX_PUSH_MB: Sie begrenzt die ganze Anfrage, nicht nur jede Datei.
MAX_FOLDER_FILES = 500
HISTORY_PER_PAGE = 50
MAIN_REF = BRANCH.decode("ascii")

FLASH = {
    "created": ("success", "Das Repository ist angelegt. Es ist noch leer."),
    "file-gone": (
        "info",
        "Diese Datei gibt es auf main nicht mehr. Der Verlauf zeigt ihre früheren Stände.",
    ),
    "uploaded": ("success", "Hochgeladen. Der Stand steht im Verlauf."),
    "uploaded-git": (
        "success",
        "Hochgeladen. Dateien in Ordnern namens .git wurden übersprungen. Der Stand steht im"
        " Verlauf.",
    ),
    "same": ("info", "Nichts geändert: Die Dateien entsprechen dem aktuellen Stand."),
    "conflict": (
        "error",
        "Nicht gespeichert: Inzwischen gibt es einen neueren Stand. Bitte die Seite neu laden"
        " und erneut versuchen.",
    ),
    "upload-none": ("error", "Nicht gespeichert: Es war keine Datei ausgewählt."),
    "upload-name": (
        "error",
        "Nicht gespeichert: Ein Datei- oder Ordnername ist leer, zu lang, enthält ein"
        ' unerlaubtes Zeichen (< > : " | ? * \\) oder ist unter Windows nicht möglich.',
    ),
    "upload-large": ("error", "Nicht gespeichert: Eine Datei ist größer als erlaubt."),
    "upload-many": ("error", f"Nicht gespeichert: höchstens {MAX_UPLOAD_FILES} Dateien je Stand."),
    "upload-many-folder": (
        "error",
        f"Nicht gespeichert: höchstens {MAX_FOLDER_FILES} Dateien je Ordner.",
    ),
    "upload-deep": ("error", "Nicht gespeichert: Die Ordner sind zu tief verschachtelt."),
    "comment": ("error", "Nicht gespeichert: Der Kommentar zum Stand fehlt."),
    "edited": ("success", "Gespeichert. Der Stand steht im Verlauf."),
    "created-file": ("success", "Die Datei ist angelegt. Der Stand steht im Verlauf."),
    "edit-binary": (
        "error",
        "Diese Datei lässt sich im Browser nicht bearbeiten (keine UTF-8-Textdatei oder größer"
        " als 512 KiB). Herunterladen, ändern und hochladen geht.",
    ),
    "deleted": ("success", "Die Datei ist gelöscht. Frühere Stände bleiben im Verlauf."),
    "restored": (
        "success",
        "Der frühere Stand der Datei ist wieder der aktuelle; er steht als neuer Stand im Verlauf.",
    ),
    "gone": ("error", "Diese Datei gibt es im aktuellen Stand nicht."),
    "archived": ("error", "Das Repository ist archiviert und nur noch lesbar."),
    "settings": ("success", "Die Einstellungen des Repositorys sind gespeichert."),
    "watching": ("success", "Du beobachtest dieses Repository."),
    "unwatched": ("success", "Du beobachtest dieses Repository nicht mehr."),
    "zip-large": ("error", "Zu groß für ein ZIP (mehr als 2 GiB oder 20000 Dateien)."),
    "removed": ("success", "Das Repository ist endgültig gelöscht."),
    "remove-name": (
        "error",
        "Nicht gelöscht: Zur Bestätigung muss der Name des Repositorys im Feld stehen.",
    ),
    "remove-active": (
        "error",
        "Nicht gelöscht: Nur ein archiviertes Repository lässt sich löschen.",
    ),
    "revoked": ("success", "Das Token ist widerrufen."),
    "token-bad": ("error", "Kein Token angelegt: Der Name fehlt oder die Laufzeit ist ungültig."),
    "token-many": ("error", "Kein Token angelegt: Es gibt schon zu viele gültige Token."),
    # Merge Requests (seit 3.56.0)
    "mr-created": (
        "success",
        "Der Merge Request ist angelegt. Die Beobachter sind benachrichtigt.",
    ),
    "mr-exists": ("info", "Für diesen Branch gibt es schon einen offenen Merge Request."),
    "mr-commented": ("success", "Der Kommentar ist gespeichert."),
    "mr-empty": ("error", "Nicht gespeichert: Der Kommentar ist leer."),
    "mr-merged": ("success", "Gemergt. Der Branch ist jetzt in main; er bleibt bestehen."),
    "mr-closed": ("success", "Der Merge Request ist geschlossen, ohne zu mergen."),
    "mr-reopened": ("success", "Der Merge Request ist wieder offen."),
    "mr-not-open": ("error", "Der Merge Request ist inzwischen nicht mehr in diesem Zustand."),
    "mr-conflict": (
        "error",
        "Nicht gemergt: main und der Branch haben dieselben Dateien geändert. Bitte per git"
        " zusammenführen und den Branch pushen.",
    ),
    "mr-contained": ("info", "Nichts zu mergen: Der Branch ist schon vollständig in main."),
    "mr-missing": ("error", "Den Branch dieses Merge Requests gibt es nicht mehr."),
    "mr-failed": ("error", "Nicht gemergt: Das lässt sich im Portal nicht zusammenführen."),
}


def size(value: int) -> str:
    if value < 1024:
        return f"{value} B"
    if value < 1024 * 1024:
        return f"{value / 1024:.1f} KiB".replace(".", ",")
    return f"{value / (1024 * 1024):.1f} MiB".replace(".", ",")


_UNITS = (
    (365 * 86400, "Jahr", "Jahren"),
    (30 * 86400, "Monat", "Monaten"),
    (86400, "Tag", "Tagen"),
    (3600, "Stunde", "Stunden"),
    (60, "Minute", "Minuten"),
)
_WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
_MONTHS = (
    "Januar",
    "Februar",
    "März",
    "April",
    "Mai",
    "Juni",
    "Juli",
    "August",
    "September",
    "Oktober",
    "November",
    "Dezember",
)


def ago(value: datetime, now: datetime | None = None) -> str:
    """Abstand zu jetzt in Worten (seit 3.56.0): „vor 3 Stunden“."""
    seconds = ((now or datetime.now(UTC)) - value).total_seconds()
    for step, one, many in _UNITS:
        if seconds >= step:
            count = int(seconds // step)
            return f"vor {count} {one if count == 1 else many}"
    return "gerade eben"


def day_label(value: datetime, zone: tzinfo) -> str:
    """Kopf eines Tages im Verlauf (seit 3.56.0): „Mittwoch, 10. Dezember 2026“."""
    local = value.astimezone(zone)
    return f"{_WEEKDAYS[local.weekday()]}, {local.day}. {_MONTHS[local.month - 1]} {local.year}"


def join(parts: Sequence[str]) -> str:
    return "/".join(quote(part, safe="") for part in parts)


def href(repo: RepoRow, page: str = "", parts: Sequence[str] = (), at: str | None = None) -> str:
    """Adresse einer Seite des Repositorys; ``at`` ist ein früherer Stand."""
    tail = f"/{page}" if page else "/"
    if parts:
        tail = f"{tail}/{join(parts)}"
    return f"{PREFIX}/r/{repo.name}{tail}" + (f"?at={quote(at, safe='')}" if at else "")


def back(repo: RepoRow, parts: Sequence[str], msg: str, page: str = "tree") -> Response:
    """Zurück zum Ordner oder zur Datei, mit einer Meldung."""
    target = href(repo, page, parts) if parts else href(repo)
    return RedirectResponse(f"{target}?msg={msg}", status_code=303)
