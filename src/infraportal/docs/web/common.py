"""Dokumentation: Konstanten und Hilfsfunktionen der Oberfläche."""

from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import quote, unquote

from ... import teamscope
from ...config import DOCS_APP
from ...ui.kit import APP_CSP
from ..markdown import Resolve
from ..readability import LEVEL_UNREADABLE, RULES_VERSION, Rating, load, rate
from ..repository import Doc, DocRepository, FolderSettings
from ..store import MAX_UPLOAD_BYTES, NotFoundError, Store, clean

logger = logging.getLogger("infraportal.docs.web")

PREFIX = f"/{DOCS_APP}"
DOCS_CSP = APP_CSP + "; frame-src 'self'"
"""Die Seiten der Dokumentation dürfen einen Rahmen mit eigenem Inhalt zeigen: das PDF eines
Dokuments (``/pdf/…``). Mehr ist es nicht; ``object-src`` bleibt gesperrt."""
PDF_MAGIC = b"%PDF-"
PDF_SUFFIX = ".pdf"
PDF_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'self'; sandbox",
    "X-Frame-Options": "SAMEORIGIN",
}
"""Nur die Antwort von ``/pdf/…``: Sie darf in eine Seite des Portals eingebettet werden,
sonst nirgends, und lädt selbst nichts nach. Gemessen mit Edge 159 und Chrome 159: Der
eingebaute Betrachter braucht keine weitere Quelle und läuft auch mit ``sandbox``."""
NARROW_TEXT_CHARS = 20_000
"""So viel herausgelesenen Text trägt die PDF-Ansicht für schmale Bildschirme mit; der ganze
Text steht in der Ansicht „Text“."""
_PACKAGE_DIR = Path(__file__).parent.parent
# Ein Dokument fasst höchstens 512 KiB; im Formular braucht ein Umlaut bis zu sechs Zeichen
# (2 MiB). Eine hochgeladene Datei darf 20 MiB groß sein, dazu kommt der Rahmen des
# Formulars; zusammen bleibt das unter der Grenze von IIS (21 MiB).
_MAX_BODY_BYTES = MAX_UPLOAD_BYTES + 512 * 1024
SYNC_SECONDS = 30.0
"""So oft höchstens gleicht eine Seite die Tabelle eines Sachgebiets mit der Freigabe ab; nach
dem Speichern über das Portal sofort."""
MAX_COMMENT = 200
EXPORT_STALE_DAYS = 2
OCR_PER_RUN = 300
"""So viele Bilder liest der stündliche Lauf höchstens; der Rest folgt im nächsten."""
SCAN_PDFS_PER_RUN = 300
"""So viele PDF sieht der stündliche Lauf höchstens auf gescannte Seiten durch."""
SCAN_PAGES_PER_RUN = 200
"""Hat der Lauf so viele gescannte Seiten gelesen, beginnt er kein weiteres PDF; der Rest folgt
im nächsten. Bei 2 bis 6 s je Seite sind das 7 bis 20 Minuten der Stunde."""
INDEX_PER_PAGE = 5
"""So viele Dokumente liest eine Seite höchstens für die Suche nach; den Rest holt der
stündliche Lauf."""
INDEX_PAGE_BYTES = 2 * 1024 * 1024
"""Größere Dateien liest nur der stündliche Lauf, nie eine Seite."""

_FLASH = {
    "added": ("success", "Das Dokument wurde angelegt."),
    "ocr_done": ("success", "Der Text des Bildes wurde erkannt."),
    "ocr_failed": (
        "error",
        "Die Texterkennung ist an diesem Bild gescheitert; der Grund steht unten.",
    ),
    "ocr_off": ("error", "Die Texterkennung ist auf diesem Server nicht eingerichtet."),
    "ocr_empty": ("error", "Zu diesem Bild gibt es keinen erkannten Text."),
    "ocr_exists": (
        "error",
        "Neben dem Bild liegt schon ein Dokument mit diesem Namen, oder der Name des Bildes"
        " taugt nicht als Dokumentname.",
    ),
    "saved": ("success", "Gespeichert. Der Stand liegt als Version im Verlauf."),
    "same": ("info", "Nichts geändert: Der Text entspricht dem gespeicherten Stand."),
    "tags": ("success", "Die Schlagwörter sind gespeichert."),
    "tags-changed": (
        "error",
        "Nicht gespeichert: Die Schlagwörter wurden inzwischen geändert. Die Seite zeigt den"
        " aktuellen Stand.",
    ),
    "archived": (
        "success",
        "Das Dokument ist archiviert: Es fehlt in Ordnerbaum, Suche und Listen; die Datei bleibt.",
    ),
    "unarchived": ("success", "Das Dokument ist wieder im Ordnerbaum und in der Suche."),
    "export_large": (
        "error",
        "Der Ordner ist für einen Export zu groß (mehr als 2 GiB oder 20000 Dateien). Bitte"
        " einen Unterordner exportieren.",
    ),
    "folder": ("success", "Der Ordner wurde angelegt."),
    "uploaded": ("success", "Hochgeladen. Word, PDF und Markdown sind jetzt Dokumente."),
    "upload-none": ("error", "Es kam keine Datei an. Bitte eine oder mehrere Dateien wählen."),
    "upload-partial": (
        "error",
        "Nicht alle Dateien sind hochgeladen: Eine war größer als 20 MiB, ihr Name taugte "
        "nicht, oder es gab sie zu oft. Die übrigen liegen im Ordner.",
    ),
    "upload-failed": (
        "error",
        "Nichts hochgeladen: Die Dateien waren größer als 20 MiB, ihr Name taugte nicht, "
        "oder es gab sie zu oft.",
    ),
    "folder-bad": (
        "error",
        "Der Ordner wurde nicht angelegt: Der Name ist leer, zu lang, enthält unerlaubte "
        "Zeichen oder ist hier schon vergeben.",
    ),
    "settings": ("success", "Die Einstellungen des Ordners sind gespeichert."),
    "settings-changed": (
        "error",
        "Nicht gespeichert: Die Einstellungen des Ordners wurden inzwischen geändert. Die Seite"
        " zeigt den aktuellen Stand.",
    ),
    "review": ("success", "Zuständige Person, Datum und Status sind gespeichert."),
    "confirmed": ("success", "Als geprüft bestätigt. Die nächste Prüfung ist eingetragen."),
    "review-bad": (
        "error",
        "Nichts gespeichert: Es braucht eine zuständige Person aus dem {TERM.one} und ein "
        "Datum, das nicht in der Vergangenheit liegt.",
    ),
    "assigned": ("success", "Die gewählten Dokumente sind zugeordnet."),
    "reported": ("success", "Danke. Die Meldung steht am Dokument und in der Pflegeliste."),
    "report-bad": ("error", "Die Meldung war leer."),
    "report-closed": ("success", "Die Meldung ist erledigt."),
    "voted": ("success", "Danke für die Rückmeldung."),
    "watching": ("success", "Du beobachtest dieses Dokument."),
    "unwatched": ("success", "Du beobachtest dieses Dokument nicht mehr."),
    "proposed": (
        "success",
        "Dein Text ist als Änderungsantrag gespeichert. Die Leitung des {TERM.genitive} gibt ihn"
        " frei.",
    ),
    "accepted": ("success", "Der Antrag ist angenommen; der Text ist jetzt der aktuelle Stand."),
    "rejected": ("success", "Der Antrag ist abgelehnt."),
    "withdrawn": ("success", "Der Antrag ist zurückgezogen."),
    "decided": ("info", "Über diesen Antrag ist schon entschieden."),
    "restored": (
        "success",
        "Der frühere Stand ist wieder der aktuelle; er steht als neue Version im Verlauf.",
    ),
}


def tag_values(doc: Doc) -> dict[str, str]:
    """Das Formular „Schlagwörter“ mit dem gespeicherten Stand."""
    return {"tags": ", ".join(doc.tags)}


def folder_values(settings: FolderSettings) -> dict[str, str]:
    """Das Formular „Einstellungen des Ordners“ mit dem gespeicherten Stand."""
    return {
        "template": settings.template,
        "review_months": str(settings.review_months or ""),
        "approval": {True: "1", False: "0", None: ""}[settings.approval],
    }


def href(parts: tuple[str, ...], page: str = "view") -> str:
    """Adresse einer Seite zu einem Pfad der Ablage."""
    tail = "/".join(quote(part, safe="") for part in parts)
    return f"{PREFIX}/{page}/{tail}" if tail else f"{PREFIX}/"


def _rating(doc: Doc, findings: str | None) -> Rating:
    return rate(None if findings is None else load(findings), doc.title)


def ratings(docs: DocRepository, team: str = "") -> list[tuple[Doc, Rating]]:
    """„Maschinenlesbar“ für die sichtbaren, nicht archivierten Dokumente: gespeicherte
    Befunde zum Inhalt und der Titel von heute. Liest keine Datei."""
    return [(doc, _rating(doc, findings)) for doc, findings in docs.findings(RULES_VERSION, team)]


def rating_of(docs: DocRepository, doc: Doc) -> Rating:
    """Wie ``ratings``, für ein Dokument (auch ein archiviertes)."""
    found = docs.findings(RULES_VERSION, doc_id=doc.id)
    return _rating(doc, found[0][1] if found else None)


def flagged(rated: list[tuple[Doc, Rating]]) -> list[tuple[Doc, Rating]]:
    """Was in der Pflegeliste steht: „nicht lesbar“ zuerst, dann „mit Hinweisen“."""
    chosen = [item for item in rated if item[1].flagged]
    return sorted(chosen, key=lambda item: item[1].level != LEVEL_UNREADABLE)


def resolver(store: Store, folder: tuple[str, ...], page: str) -> Resolve:
    """Ziel eines Links im Dokument, relativ zu dessen Ordner; nur, was es gibt und was der
    Benutzer sieht."""

    def resolve(target: str) -> str | None:
        path = unquote(target.partition("#")[0])
        base = [] if path.startswith("/") else list(folder)
        for part in path.strip("/").split("/"):
            if part in ("", "."):
                continue
            if part == "..":
                if not base:
                    return None
                base.pop()
            else:
                base.append(part)
        try:
            parts = clean("/".join(base))
            if not parts or not teamscope.allows(parts[0]):
                return None
            entry = store.entry(parts)
        except NotFoundError:
            return None
        if page == "raw" and not entry.is_image:
            return None
        return href(parts, page)

    return resolve
