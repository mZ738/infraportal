"""Bilder am Formular der Anwendung Tickets (seit 4.6.0): prüfen, benennen, ans Ticket hängen.

Screenshots kommen mit dem Formular (Dateiauswahl oder Strg+V). Das Portal lädt sie als Anhang
nach Azure DevOps und setzt sie hinter den Text der Beschreibung; das Textfeld bleibt Text.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from dataclasses import dataclass, replace

from ..integrations.azuredevops.client import WorkItemDraft
from .form import FormError

MAX_IMAGES = 5
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES_BYTES = 20 * 1024 * 1024
"""Alle Bilder eines Tickets zusammen: Mit dem Rest des Formulars bleibt die Anfrage unter der
Grenze, die IIS für das Portal setzt (21 MiB)."""
FIELD = "images"
KINDS = "PNG, JPEG, GIF oder WebP"
RESELECT = " Die Bilder bitte neu auswählen."
"""Hängt die Seite ohne JavaScript an jede Meldung: Der Browser füllt eine Dateiauswahl nie vor."""
_MAX_STEM = 80
_UNSAFE = re.compile(r"[^\w .()-]+")
_GENERIC = frozenset({"image", "bild", "screenshot", "unbenannt", "untitled", "clipboard"})
_ENDINGS = {".png": (".png",), ".jpg": (".jpg", ".jpeg"), ".gif": (".gif",), ".webp": (".webp",)}

Upload = Callable[[str, str, bytes], str]
"""(Projekt, Dateiname, Inhalt) → Adresse des Anhangs (``AzureDevOpsClient.upload_attachment``)."""


@dataclass(frozen=True)
class TicketImage:
    name: str
    """Dateiname im Ticket: ohne Pfad, nur sichere Zeichen, Endung nach dem Inhalt."""
    data: bytes


def image_kind(data: bytes) -> str | None:
    """Endung nach dem Anfang der Datei (``.png``, ``.jpg``, ``.gif``, ``.webp``), sonst None.

    Name und gemeldeter Typ zählen nicht. SVG gehört nicht dazu: Es kann Skript enthalten."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def image_name(raw: str, kind: str, number: int) -> str:
    """Name für das Ticket. Ohne brauchbaren Namen (aus der Zwischenablage heißt ein Bild meist
    ``image.png``) gilt „Screenshot <Nummer>“."""
    base = raw.replace("\\", "/").rsplit("/", 1)[-1]
    stem, dot, suffix = base.rpartition(".")
    if not dot:
        stem, suffix = base, ""
    ending = "." + suffix.lower()
    if ending not in {known for group in _ENDINGS.values() for known in group}:
        # Keine Bild-Endung: Der Punkt gehört zum Namen („Fehler 12.30 Uhr“).
        stem, ending = base, ""
    stem = " ".join(_UNSAFE.sub("-", stem).split()).strip(".- ")[:_MAX_STEM].rstrip(".- ")
    if not stem or stem.casefold() in _GENERIC:
        stem = f"Screenshot {number}"
    return stem + (ending if ending in _ENDINGS[kind] else kind)


def read_images(files: list[tuple[str, bytes]]) -> tuple[TicketImage, ...]:
    """Prüft die hochgeladenen Dateien: (Name, Inhalt) → Bilder; ``FormError`` am Feld „Bilder“.

    Leere Einträge ohne Namen schickt der Browser für eine unbenutzte Dateiauswahl; sie zählen
    nicht."""
    sent = [(name, data) for name, data in files if name or data]
    if len(sent) > MAX_IMAGES:
        raise FormError(f"Höchstens {MAX_IMAGES} Bilder je Ticket.", FIELD)
    images: list[TicketImage] = []
    for number, (raw, data) in enumerate(sent, start=1):
        label = f"Bild {number}"
        if not data:
            raise FormError(f"{label} ist leer.", FIELD)
        if len(data) > MAX_IMAGE_BYTES:
            raise FormError(
                f"{label} ist größer als {MAX_IMAGE_BYTES // (1024 * 1024)} MiB.", FIELD
            )
        kind = image_kind(data)
        if kind is None:
            raise FormError(f"{label} ist kein Bild im Format {KINDS}.", FIELD)
        images.append(TicketImage(image_name(raw, kind, number), data))
    if sum(len(image.data) for image in images) > MAX_IMAGES_BYTES:
        raise FormError(
            f"Die Bilder sind zusammen größer als {MAX_IMAGES_BYTES // (1024 * 1024)} MiB.", FIELD
        )
    return tuple(images)


def images_html(images: list[tuple[str, str]]) -> str:
    """(Name, Adresse) je Bild als HTML für das Ende der Beschreibung: ein ``div`` je Bild."""
    return "".join(
        f'<div><img src="{html.escape(url)}" alt="{html.escape(name)}"></div>'
        for name, url in images
    )


def attach(draft: WorkItemDraft, images: tuple[TicketImage, ...], upload: Upload) -> WorkItemDraft:
    """Lädt die Bilder hoch und liefert das Ticket mit ihnen: hinter dem Text der Beschreibung
    und als Anhang. Ohne Bild bleibt das Ticket, wie es ist; ein Fehler von ``upload`` geht
    weiter, und es entsteht kein Ticket."""
    if not images:
        return draft
    stored = [(image.name, upload(draft.project, image.name, image.data)) for image in images]
    return replace(
        draft,
        description_html=draft.description_html + images_html(stored),
        attachments=tuple(url for _, url in stored),
    )
