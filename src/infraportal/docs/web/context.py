"""Dokumentation: was die Module der Oberfläche von create_app bekommen."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

from starlette.background import BackgroundTask

from ...db import Database
from ...repository import Session
from ...ui.kit import Note, Render
from ..codewatch import CodeWatch
from ..gaps import InventorySource
from ..notify import Notice
from ..ocr import ImageRepository
from ..repository import Doc, DocRepository, Person
from ..review import ReviewService
from ..store import Store
from ..wordview import WordCache
from ..workflow import WorkflowRepository


@dataclass(frozen=True)
class ExportState:
    """Täglicher Notfall-Export: wohin, und je Sachgebiet der Stand des ZIP."""

    directory: str
    problem: str
    items: tuple[tuple[str, str, bool], ...]
    """(Sachgebiet, zuletzt geschrieben als Text oder leer, zu alt oder fehlt)."""


@dataclass(frozen=True)
class DocsContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    store: Store
    render: Render
    note: Note
    database: Database
    allowed: Callable[[Session | None], Callable[[str], bool]]
    """Für ``#``-Verweise: darf dieser Benutzer die Anwendung öffnen (eingeschaltet und Rolle)?"""
    locate: Callable[[str], tuple[str, ...]]
    """Pfad aus der Adresse als Ebenen, sonst 404 (auch wenn das Sachgebiet ihn verbirgt)."""
    teams: Callable[[], list[str]]
    """Die obersten Ordner, die dieser Benutzer sieht."""
    server_products: Callable[[], list[tuple[str, str]]]
    """Je Server mit Sachgebiet und Produkten: (Sachgebiet, Produkte mit Komma). Die Tabelle
    gehört dem Firewall-Management; die Abfrage übergibt die Oberfläche des Portals."""
    docs: DocRepository
    sync: Callable[..., None]
    """``sync(team, force=False)``: Tabelle des Sachgebiets mit der Freigabe abgleichen;
    ohne ``force`` höchstens alle ``SYNC_SECONDS``."""
    images: ImageRepository
    """Aus Bildern erkannter Text."""
    word: WordCache
    """Word-Dateien als Seite, zuletzt umgewandelte im Speicher."""
    read_image: Callable[[tuple[str, ...]], str] | None
    """Erkennt den Text eines Bildes jetzt und liefert das Problem (leer: gelungen); None,
    wenn auf dem Server keine Texterkennung eingerichtet ist (weder die Bibliothek tesserocr
    noch das Programm Tesseract)."""
    stamp: Callable[[], str]
    """Jetzt als Text in der Zeitzone der Anzeige, für den Notfall-Export."""
    exports: Callable[[], ExportState | None]
    """Stand des täglichen Notfall-Exports; None, wenn kein Ordner eingestellt ist."""
    today: Callable[[], date]
    """Das heutige Datum in der Zeitzone der Anzeige."""
    record: Callable[[str, tuple[str, ...], str], Doc | None]
    """Nach dem Speichern über das Portal: abgleichen und den Änderungskommentar an der
    neuesten Version vermerken (Benutzername, Pfad, Kommentar); liefert das Dokument."""
    flow: WorkflowRepository
    review: ReviewService
    code: CodeWatch
    """Dateien im Git, auf die Dokumente verweisen."""
    people: Callable[[str], list[Person]]
    """Wer in diesem Sachgebiet zuständig sein kann."""
    announce: Callable[[Sequence[int], Notice], BackgroundTask | None]
    """Nachricht an diese Benutzer, nach der Antwort; None, wenn nichts zu verschicken ist."""
    inventory: InventorySource | None = None
    """Server mit ihren Angaben für die Doku-Lücken der Pflegeliste."""
