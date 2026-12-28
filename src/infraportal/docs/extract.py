"""Dokumentation: Text aus Dokumenten für die Suche.

Markdown ist schon Text. Word (``.docx``) ist ein ZIP mit XML und wird mit der Standardbibliothek
gelesen. PDF liest pypdf: hier nur die
Textebene. Ein gescanntes PDF hat keine; seine Seiten liest der stündliche Lauf mit der
Texterkennung (``scan``). Das alte Word-Format (``.doc``) wird nicht gelesen.

Gelesen wird nie mehr als ``MAX_FILE_BYTES`` je Datei und nie mehr als ``MAX_TEXT_CHARS`` Text;
eine Datei, die sich nicht lesen lässt, bekommt einen Vermerk statt eines Fehlers.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

from pypdf import PdfReader as _PdfFile

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_TEXT_CHARS = 2_000_000
MAX_XML_BYTES = 30 * 1024 * 1024

SOURCE_MARKDOWN = "md"
SOURCE_WORD = "docx"
SOURCE_PDF = "pdf"
SOURCE_SCAN = "pdf-ocr"
"""PDF, dessen Text ganz oder zum Teil aus der Texterkennung stammt (``scan``)."""
SOURCE_NONE = ""

_WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class Extracted:
    source: str
    text: str
    problem: str = ""
    pages: int = 0
    """Seiten eines PDF, soweit gelesen; 0 = unbekannt (für ``readability``)."""


PdfReader = Callable[[Path], str]
"""Liest den Text einer PDF-Datei, die Seiten mit ``PAGE_BREAK`` getrennt; wirft bei einer
Datei, die sich nicht lesen lässt."""

PAGE_BREAK = "\f"
"""Seitenwechsel im gelesenen Text (wie bei pdftotext); ``tidy`` macht daraus ein Leerzeichen."""


def tidy(text: str) -> str:
    """Zwischenräume zusammengezogen, auf die Höchstlänge gekürzt."""
    return _SPACE.sub(" ", text).strip()[:MAX_TEXT_CHARS]


def fold(text: str) -> str:
    """Für den Vergleich ohne Groß und Klein, auch bei Umlauten (SQLite kann das nur für ASCII)."""
    return tidy(text).casefold()


def docx_text(data: bytes) -> str:
    """Text der Absätze aus ``word/document.xml``; Tabellenzellen und Absätze je eine Zeile."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        info = archive.getinfo("word/document.xml")
        if info.file_size > MAX_XML_BYTES:
            raise ValueError("Dokument zu groß")
        xml = archive.read(info)
    # Kein DTD, keine Entitäten: Ein Word-Dokument braucht sie nicht, ein Angriff schon.
    if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
        raise ValueError("Dokument mit DTD")
    root = ElementTree.fromstring(xml)  # noqa: S314 - DTD und Entitäten oben ausgeschlossen
    lines: list[str] = []
    for paragraph in root.iter(f"{_WORD_NS}p"):
        pieces: list[str] = []
        for node in paragraph.iter():
            if node.tag == f"{_WORD_NS}t" and node.text:
                pieces.append(node.text)
            elif node.tag in (f"{_WORD_NS}tab", f"{_WORD_NS}br"):
                pieces.append(" ")
        line = "".join(pieces).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


class UnreadableError(Exception):
    """Die Datei ist in Ordnung, ihr Text aber nicht zu haben; die Meldung nennt den Grund."""


def pdf_reader() -> PdfReader:
    """Der Leser für PDF."""

    def read(path: Path) -> str:
        reader = _PdfFile(str(path))
        if reader.is_encrypted:
            raise UnreadableError("mit Kennwort geschützt")
        pieces: list[str] = []
        size = 0
        for page in reader.pages:
            text = page.extract_text() or ""
            pieces.append(text)
            size += len(text)
            if size > MAX_TEXT_CHARS:
                break
        return PAGE_BREAK.join(pieces)

    return read


def extract(path: Path, name: str, pdf: PdfReader | None) -> Extracted:
    """Text einer Datei nach ihrer Endung. Wirft nie: Ein Problem steht im Ergebnis."""
    suffix = name.lower().rpartition(".")[2]
    try:
        size = path.stat().st_size
    except OSError as exc:
        return Extracted(SOURCE_NONE, "", f"nicht lesbar ({type(exc).__name__})")
    if size > MAX_FILE_BYTES:
        return Extracted(SOURCE_NONE, "", f"größer als {MAX_FILE_BYTES // (1024 * 1024)} MiB")
    try:
        if suffix == "md":
            raw = path.read_bytes()
            try:
                return Extracted(SOURCE_MARKDOWN, tidy(raw.decode("utf-8-sig")))
            except UnicodeDecodeError:
                return Extracted(SOURCE_MARKDOWN, tidy(raw.decode("cp1252", errors="replace")))
        if suffix == "docx":
            return Extracted(SOURCE_WORD, tidy(docx_text(path.read_bytes())))
        if suffix == "pdf":
            if pdf is None:
                return Extracted(SOURCE_NONE, "", "PDF wird nicht gelesen (Bibliothek fehlt)")
            raw = pdf(path)
            text = tidy(raw)
            if not text:
                return Extracted(SOURCE_PDF, "", "kein Text (vermutlich gescannt)")
            return Extracted(SOURCE_PDF, text, pages=raw.count(PAGE_BREAK) + 1)
    except UnreadableError as exc:
        return Extracted(SOURCE_NONE, "", str(exc))
    except Exception as exc:  # Eine kaputte Datei darf die Suche nicht anhalten.
        return Extracted(SOURCE_NONE, "", f"nicht lesbar ({type(exc).__name__})")
    # Bilder und alles Übrige: kein Text, aber auch kein Problem, das jemand beheben könnte.
    return Extracted(SOURCE_NONE, "")
