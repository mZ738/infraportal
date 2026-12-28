"""Dokumentation: Text aus gescannten PDF-Seiten mit der Texterkennung.

Ein gescanntes PDF hat keine Textebene: Jede Seite ist ein Bild. Der stündliche Lauf holt das
Bild je Seite mit pypdf heraus (ohne Pillow, ohne ein weiteres Programm), schreibt es in eine
Datei und lässt es von der Texterkennung lesen (``ocr.recognize``, derselbe Weg wie bei Fotos).
Das PDF selbst bleibt unverändert; der Text dient Suche, Textansicht und der Prüfung
„maschinenlesbar“.

Eine Seite gilt als gescannt, wenn sie fast keinen Text hat und Bilder sie fast ganz bedecken
(``SCAN_TEXT_CHARS``, ``SCAN_COVERAGE``). Seiten mit Text bleiben, wie pypdf sie liest.

Gelesen werden die Bildformate, die ohne Umrechnung als Datei herauskommen: JPEG, JPEG 2000,
Fax-Kodierung (CCITT, von pypdf als TIFF verpackt) und unkomprimierte bzw. mit Flate gepackte
Pixel in Grau, Schwarzweiß oder RGB (hier mit einem PNM-Kopf versehen). Nicht gelesen werden
JBIG2 (bräuchte ein weiteres Programm), Bilder mit Farbpalette, gedrehte Seiten und Seiten aus
sehr vielen Einzelbildern; sie bleiben unerkannt und werden mit dem Grund benannt.
"""

from __future__ import annotations

import math
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from pypdf import PdfReader
from pypdf.generic import ContentStream

from .extract import MAX_TEXT_CHARS, PAGE_BREAK, SOURCE_PDF, SOURCE_SCAN, Extracted, tidy
from .ocr import Recognized, Way, recognize
from .readability import Facts
from .repository import ScanState

SCAN_VERSION = 1
"""Stand dieses Lesers. Wer Formate oder Grenzen ändert, zählt hoch: Dann liest der stündliche
Lauf alle PDF neu."""

SCAN_TEXT_CHARS = 20
"""Eine Seite mit weniger Zeichen Text kann gescannt sein (Seitenzahl, Stempel)."""
SCAN_COVERAGE = 0.8
"""… wenn Bilder zusammen mindestens diesen Anteil der Seite bedecken. Gemessen:
Beides zusammen traf alle 35 gescannten Testseiten und keine Seite mit Text und Logo."""
MAX_SCAN_PAGES = 50
"""So viele gescannte Seiten liest der Lauf je PDF höchstens. Eine Seite mit 300 dpi brauchte in
der Messung rund 2 s mit den schnellen und rund 6 s mit den genauen Sprachdaten: 50 Seiten sind
bis zu 5 Minuten, in denen kein anderes Bild erkannt wird."""
MAX_SCAN_SECONDS = 600
"""Nach dieser Zeit beginnt der Lauf an einem PDF keine weitere Seite (doppelt so viel, wie 50
gewöhnliche Seiten brauchen)."""
MAX_PAGE_PIXELS = 25_000_000
"""Größere Seitenbilder bleiben unerkannt. DIN A4 hat bei 300 dpi 8,7 und bei 500 dpi 24
Millionen Bildpunkte; ein Graubild dieser Größe bleibt als Datei unter ``ocr.MAX_IMAGE_BYTES``.
Geprüft wird vor dem Entpacken an den Maßen, die das PDF nennt, bei JPEG und JPEG 2000 zudem
an den Maßen in den Bilddaten. Entpackt pypdf mehr als 75 MB, bricht es von sich aus ab."""
MAX_PAGE_IMAGES = 8
"""Eine Seite aus mehr Einzelbildern (Streifen, Kacheln) wird nicht gelesen: An jeder
Schnittkante geht Text verloren."""

REASON_PAGES = f"mehr als {MAX_SCAN_PAGES} gescannte Seiten"
REASON_TIME = f"Zeitgrenze von {MAX_SCAN_SECONDS // 60} Minuten erreicht"
REASON_SIZE = f"Seitenbild größer als {MAX_PAGE_PIXELS // 1_000_000} Millionen Bildpunkte"
REASON_PARTS = f"mehr als {MAX_PAGE_IMAGES} Bilder auf der Seite"
REASON_TURNED = "Seite gedreht"
REASON_PALETTE = "Bild mit Farbpalette"
REASON_FORM = "Bildformat wird nicht gelesen"
REASON_BROKEN = "Bild nicht lesbar"

_FILES = {"/DCTDecode": ".jpg", "/JPXDecode": ".jp2", "/CCITTFaxDecode": ".tif"}
_NAMED = {"/JBIG2Decode": "Bildformat JBIG2"}
_GRAY = ("/DeviceGray", "/CalGray", "/G")
_RGB = ("/DeviceRGB", "/CalRGB", "/RGB")
_INVERT = bytes(255 - value for value in range(256))
_UPRIGHT = 0.01
"""So viel Schräge (Anteil der Drehung an der Matrix) gilt noch als aufrecht."""
_MAX_NOTE_GROUPS = 4

Matrix = tuple[float, float, float, float, float, float]
Recognize = Callable[[Way, Path], Recognized]


class UnsupportedError(Exception):
    """Dieses Seitenbild liest die Texterkennung nicht; die Meldung nennt den Grund."""


@dataclass(frozen=True)
class Scanned:
    """Was die Texterkennung aus einem PDF gewonnen hat."""

    text: str
    """Der Text aller Seiten, mit ``PAGE_BREAK`` getrennt: Seiten mit Textebene unverändert,
    gescannte mit dem erkannten Text."""
    pages: int
    scanned: int = 0
    """Seiten, die als gescannt gelten."""
    recognized: int = 0
    """Gescannte Seiten, auf denen Text erkannt wurde."""
    note: str = ""
    """Welche gescannten Seiten ohne Text blieben und warum; leer, wenn keine."""


# --- Seite und Bilder ----------------------------------------------------------------------------


def _multiply(m: Matrix, n: Matrix) -> Matrix:
    return (
        m[0] * n[0] + m[1] * n[2],
        m[0] * n[1] + m[1] * n[3],
        m[2] * n[0] + m[3] * n[2],
        m[2] * n[1] + m[3] * n[3],
        m[4] * n[0] + m[5] * n[2] + n[4],
        m[4] * n[1] + m[5] * n[3] + n[5],
    )


def placements(page: Any, reader: PdfReader) -> list[tuple[str, Matrix]]:
    """Was die Seite zeichnet: Name und Matrix je ``Do``, in der Reihenfolge des Inhalts. Nur
    die oberste Ebene; ein Bild in einem eingebetteten Formular zählt nicht."""
    contents = page.get_contents()
    if contents is None:
        return []
    matrix: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    stack: list[Matrix] = []
    drawn: list[tuple[str, Matrix]] = []
    for operands, operator in ContentStream(contents, reader).operations:
        if operator == b"q":
            stack.append(matrix)
        elif operator == b"Q" and stack:
            matrix = stack.pop()
        elif operator == b"cm" and len(operands) == 6:
            a, b, c, d, e, f = (float(value) for value in operands)
            matrix = _multiply((a, b, c, d, e, f), matrix)
        elif operator == b"Do" and operands:
            drawn.append((str(operands[0]), matrix))
    return drawn


def page_images(page: Any, reader: PdfReader) -> tuple[list[Any], float, bool]:
    """Die Bilder der Seite in der Reihenfolge, in der sie gezeichnet werden, der Anteil der
    Seite, den sie zusammen bedecken, und ob alle aufrecht stehen."""
    resources = page.get("/Resources")
    objects = resources.get_object().get("/XObject") if resources is not None else None
    if objects is None:
        return [], 0.0, True
    objects = objects.get_object()
    box = page.mediabox
    area = float(box.width) * float(box.height)
    images: list[Any] = []
    covered = 0.0
    upright = int(page.get("/Rotate", 0) or 0) % 360 == 0
    for name, (a, b, c, d, _e, _f) in placements(page, reader):
        if name not in objects:
            continue
        image = objects[name].get_object()
        if image.get("/Subtype") != "/Image":
            continue
        images.append(image)
        covered += abs(a * d - b * c)
        size = abs(a) + abs(b) + abs(c) + abs(d)
        if a <= 0 or d <= 0 or (size and (abs(b) + abs(c)) / size > _UPRIGHT):
            upright = False
    return images, (covered / area if area > 0 else 0.0), upright


def _filters(image: Any) -> list[str]:
    raw = image.get("/Filter")
    if raw is None:
        return []
    raw = raw.get_object() if hasattr(raw, "get_object") else raw
    return [str(item) for item in raw] if isinstance(raw, list) else [str(raw)]


def _components(image: Any) -> int:
    """Farbkanäle je Bildpunkt: 1 (Grau) oder 3 (RGB); wirft bei allem anderen."""
    space = image.get("/ColorSpace")
    space = space.get_object() if hasattr(space, "get_object") else space
    if isinstance(space, list) and space:
        kind = str(space[0])
        if kind == "/Indexed":
            raise UnsupportedError(REASON_PALETTE)
        if kind == "/ICCBased" and len(space) > 1:
            count = int(space[1].get_object().get("/N", 0))
            if count in (1, 3):
                return count
        space = kind
    if str(space) in _GRAY:
        return 1
    if str(space) in _RGB:
        return 3
    raise UnsupportedError(REASON_FORM)


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    """(Breite, Höhe) aus dem Kopf eines JPEG; None, wenn keiner zu finden ist."""
    at = 2
    while at + 9 < len(data) and data[at] == 0xFF:
        marker = data[at + 1]
        if marker == 0xFF:
            at += 1
            continue
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return int.from_bytes(data[at + 7 : at + 9]), int.from_bytes(data[at + 5 : at + 7])
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            at += 2
            continue
        at += 2 + int.from_bytes(data[at + 2 : at + 4])
    return None


def _jp2_size(data: bytes) -> tuple[int, int] | None:
    """(Breite, Höhe) aus einem JPEG 2000: Feld ``ihdr`` der Datei oder ``SIZ`` des Stroms."""
    head = data[:2048]
    at = head.find(b"ihdr")
    if at >= 0 and at + 12 <= len(head):
        return int.from_bytes(head[at + 8 : at + 12]), int.from_bytes(head[at + 4 : at + 8])
    at = head.find(b"\xff\x4f\xff\x51")
    if at >= 0 and at + 24 <= len(head):
        return int.from_bytes(head[at + 8 : at + 12]), int.from_bytes(head[at + 12 : at + 16])
    return None


def image_file(image: Any) -> tuple[bytes, str]:
    """Das Bild als Datei, die die Texterkennung öffnen kann: (Inhalt, Endung). Wirft
    ``UnsupportedError`` mit dem Grund, wenn es zu groß ist oder eine Form hat, die nicht gelesen
    wird."""
    width, height = int(image.get("/Width", 0)), int(image.get("/Height", 0))
    if width <= 0 or height <= 0:
        raise UnsupportedError(REASON_BROKEN)
    if width * height > MAX_PAGE_PIXELS:
        raise UnsupportedError(REASON_SIZE)
    filters = _filters(image)
    last = filters[-1] if filters else ""
    if last in _NAMED:
        raise UnsupportedError(_NAMED[last])
    if image.get("/ImageMask") or (image.get("/Decode") is not None and last not in _FILES):
        raise UnsupportedError(REASON_FORM)
    if last in _FILES:
        data = bytes(image.get_data())
        real = None
        if last == "/DCTDecode":
            real = _jpeg_size(data)
        elif last == "/JPXDecode":
            real = _jp2_size(data)
        if last != "/CCITTFaxDecode" and real is None:
            raise UnsupportedError(REASON_BROKEN)
        if real is not None and real[0] * real[1] > MAX_PAGE_PIXELS:
            raise UnsupportedError(REASON_SIZE)
        return data, _FILES[last]
    components = _components(image)
    bits = int(image.get("/BitsPerComponent", 0))
    if bits not in (1, 8) or (bits == 1 and components != 1):
        raise UnsupportedError(REASON_FORM)
    data = bytes(image.get_data())
    row = math.ceil(width * components * bits / 8)
    if len(data) < row * height:
        raise UnsupportedError(REASON_BROKEN)
    data = data[: row * height]
    if bits == 1:
        # PDF: 0 ist Schwarz. PBM: 1 ist Schwarz.
        return b"P4\n%d %d\n" % (width, height) + data.translate(_INVERT), ".pbm"
    if components == 3:
        data = data[1::3]  # Grün als Grauwert: genügt der Erkennung und bleibt klein
    return b"P5\n%d %d\n255\n" % (width, height) + data, ".pgm"


# --- Lesen ---------------------------------------------------------------------------------------


def _ranges(numbers: list[int]) -> str:
    """„Seite 3“, „Seiten 4 bis 6, 9“."""
    parts: list[str] = []
    start = previous = numbers[0]
    for number in [*numbers[1:], None]:
        if number is not None and number == previous + 1:
            previous = number
            continue
        parts.append(str(start) if start == previous else f"{start} bis {previous}")
        if number is not None:
            start = previous = number
    word = "Seite" if len(numbers) == 1 else "Seiten"
    return f"{word} {', '.join(parts)}"


def describe_gaps(gaps: dict[str, list[int]]) -> str:
    """Die unerkannten Seiten nach Grund: „Seiten 51 bis 120 (mehr als 50 gescannte Seiten)“."""
    groups = [f"{_ranges(pages)} ({reason})" for reason, pages in gaps.items()]
    if len(groups) > _MAX_NOTE_GROUPS:
        rest = sum(len(pages) for pages in list(gaps.values())[_MAX_NOTE_GROUPS:])
        groups = [*groups[:_MAX_NOTE_GROUPS], f"{rest} weitere aus anderen Gründen"]
    return ", ".join(groups)


def _page_text(way: Way, images: list[Any], folder: Path, read: Recognize) -> Recognized:
    """Der Text einer gescannten Seite aus ihren Bildern, in der Reihenfolge des Inhalts."""
    texts: list[str] = []
    problem = ""
    for number, image in enumerate(images):
        try:
            data, suffix = image_file(image)
        except UnsupportedError as exc:
            return Recognized("", str(exc))
        except Exception:  # pypdf meldet ein kaputtes Bild uneinheitlich
            return Recognized("", REASON_BROKEN)
        target = folder / f"seite-{number}{suffix}"
        try:
            target.write_bytes(data)
            del data
            result = read(way, target)
        finally:
            target.unlink(missing_ok=True)
        if result.text:
            texts.append(result.text)
        elif not problem:
            # Ohne Klammer: Der Grund steht später selbst in einer.
            problem = result.problem.replace(" (", ": ").replace(")", "")
    if texts:
        return Recognized("\n".join(texts))
    return Recognized("", problem or "kein Text erkannt")


def read_pdf(
    way: Way,
    path: Path,
    *,
    read: Recognize = recognize,
    clock: Callable[[], float] = time.monotonic,
    budget: int = MAX_SCAN_PAGES,
) -> Scanned:
    """Liest ein PDF Seite für Seite: Text der Textebene, und für gescannte Seiten der Text der
    Texterkennung, höchstens ``budget`` Seiten. Wirft bei einer Datei, die pypdf nicht öffnen
    kann; ein einzelnes Bild, das sich nicht lesen lässt, steht in ``note``."""
    reader = PdfReader(str(path))
    if reader.is_encrypted:
        raise ValueError("mit Kennwort geschützt")
    started = clock()
    pieces: list[str] = []
    gaps: dict[str, list[int]] = {}
    scanned = recognized = size = 0
    with tempfile.TemporaryDirectory(prefix="scan-") as folder:
        for number, page in enumerate(reader.pages, 1):
            text = page.extract_text() or ""
            if len(text.strip()) < SCAN_TEXT_CHARS:
                try:
                    images, covered, upright = page_images(page, reader)
                except Exception:  # eine Seite mit kaputtem Inhalt ist keine gescannte Seite
                    images, covered, upright = [], 0.0, True
                if images and covered >= SCAN_COVERAGE:
                    scanned += 1
                    if scanned > budget:
                        result = Recognized("", REASON_PAGES)
                    elif clock() - started >= MAX_SCAN_SECONDS:
                        result = Recognized("", REASON_TIME)
                    elif not upright:
                        result = Recognized("", REASON_TURNED)
                    elif len(images) > MAX_PAGE_IMAGES:
                        result = Recognized("", REASON_PARTS)
                    else:
                        result = _page_text(way, images, Path(folder), read)
                    if result.text:
                        recognized += 1
                        text = result.text
                    else:
                        gaps.setdefault(result.problem, []).append(number)
            pieces.append(text)
            size += len(text)
            if size > MAX_TEXT_CHARS:
                break
    return Scanned(PAGE_BREAK.join(pieces), len(pieces), scanned, recognized, describe_gaps(gaps))


# --- Ergebnis für Suche und Prüfung --------------------------------------------------------------


def unread(note: str) -> str:
    """Der Vermerk für ein PDF, das nur aus gescannten Seiten besteht und unerkannt blieb."""
    return f"gescannt und nicht erkannt, {note}"


def scan_state(result: Scanned) -> ScanState:
    return ScanState(result.pages, result.scanned, result.recognized, result.note)


def as_extracted(result: Scanned) -> Extracted:
    """Das Gelesene als Auszug, wie ihn Suche und Prüfung bekommen."""
    text = tidy(result.text)
    if result.recognized:
        return Extracted(SOURCE_SCAN, text, pages=result.pages)
    return Extracted(SOURCE_PDF, text, pages=result.pages if text else 0)


def judged(found: Extracted, facts: Facts, state: ScanState | None) -> tuple[Extracted, Facts]:
    """Auszug und Aufbau eines PDF, ergänzt um das, was die Texterkennung an seinen Seiten
    fand. Ohne gescannte Seiten unverändert."""
    if state is None or not state.scanned:
        return found, facts
    if not found.text and found.source == SOURCE_PDF:
        found = replace(found, problem=unread(state.note))
    return found, replace(
        facts,
        pages=state.pages,
        scanned=state.scanned,
        recognized=state.recognized,
        scan_note=state.note,
    )
