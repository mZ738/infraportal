"""Texterkennung für gescannte PDF (``docs/scan.py``, Migration 136): welche Seite als gescannt
gilt, welche Bildformate gelesen werden, die Grenzen, die Ablage für Suche, Textansicht und
Prüfung „maschinenlesbar“ und der stündliche Lauf. Die PDF entstehen hier von Hand; statt
Tesseract läuft ein kleines Skript bzw. eine Funktion. Ein Test liest eine echte Seite; er
läuft nur, wo die Bibliothek tesserocr und ihre Sprachdaten vorhanden sind."""

from __future__ import annotations

import sys
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from infraportal.config import load_settings
from infraportal.db import latest_schema_version
from infraportal.docs import ocr, scan
from infraportal.docs import readability as rd
from infraportal.docs.extract import PAGE_BREAK, SOURCE_PDF, SOURCE_SCAN, Extracted
from infraportal.docs.ocr import Engine, Recognized
from infraportal.docs.repository import DocRepository, ScanState
from infraportal.docs.web import app as docs_app

from ..conftest import base_env
from .test_aufbau import panel
from .test_dokumente import World, as_user
from .test_dokumente import world as world

FAKE = """
import re, sys
data = open(sys.argv[1], "rb").read()
assert sys.argv[2:] == ["stdout", "-l", "deu"], sys.argv
with open(__file__ + ".log", "a") as log:
    log.write(sys.argv[1].rpartition(".")[2] + "\\n")
if b"KAPUTT" in data:
    sys.exit(3)
found = re.search(rb"TEXT:([^;]*);", data)
if found:
    sys.stdout.buffer.write(found.group(1))
"""
REAL_LIBRARY = ocr.load_library
PICTURE = Path(__file__).parent / "daten" / "texterkennung.png"
WAY = Engine(("unbenutzt",))
FULL = (612.0, 0.0, 0.0, 792.0, 0.0, 0.0)
SIDE = 40


# --- PDF von Hand --------------------------------------------------------------------------------


def image(data: bytes, entries: str, width: int = SIDE, height: int = SIDE) -> bytes:
    """Ein Bild im PDF: die Einträge seines Wörterbuchs und der Strom."""
    head = (
        f"<< /Type /XObject /Subtype /Image /Width {width} /Height {height} {entries}"
        f" /Length {len(data)} >>\nstream\n"
    )
    return head.encode() + data + b"\nendstream"


def pixels(marker: bytes, size: int = SIDE * SIDE) -> bytes:
    """Bildpunkte, in denen für das Ersatzprogramm ein Text steht."""
    return marker.ljust(size, b"\xff")


def gray(marker: bytes = b"") -> bytes:
    return image(
        zlib.compress(pixels(marker)),
        "/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode",
    )


def jpeg(marker: bytes = b"", width: int = SIDE, height: int = SIDE) -> bytes:
    """Nur der Kopf eines JPEG mit seinen Maßen; für die Erkennung steht der Text dahinter."""
    frame = b"\xff\xc0\x00\x0b\x08" + height.to_bytes(2) + width.to_bytes(2) + b"\x01\x01\x11\x00"
    data = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + frame + marker
    return image(data, "/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /DCTDecode")


@dataclass
class Page:
    text: str = ""
    images: list[bytes] = field(default_factory=list)
    matrices: list[tuple[float, ...]] | None = None
    """Je Bild die Matrix; ohne Angabe bedeckt jedes die ganze Seite."""
    rotate: int = 0


def build(*pages: Page) -> bytes:
    """Ein PDF aus Seiten mit Text und Bildern."""
    objects: list[bytes] = [b"", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids: list[int] = []
    for page in pages:
        number = len(objects) + 1
        kids.append(number)
        names = [f"/Im{index}" for index in range(len(page.images))]
        refs = " ".join(f"{name} {number + 2 + index} 0 R" for index, name in enumerate(names))
        matrices = page.matrices or [FULL] * len(names)
        stream = b"".join(
            f"q {' '.join(str(value) for value in matrix)} cm {name} Do Q\n".encode()
            for name, matrix in zip(names, matrices, strict=True)
        )
        if page.text:
            stream += b"BT /F1 12 Tf 72 720 Td (" + page.text.encode("cp1252") + b") Tj ET"
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Rotate {page.rotate}"
            f" /Contents {number + 1} 0 R /Resources << /Font << /F1 3 0 R >>"
            f" /XObject << {refs} >> >> >>".encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        objects.extend(page.images)
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    listed = " ".join(f"{kid} 0 R" for kid in kids)
    objects[1] = f"<< /Type /Pages /Kids [{listed}] /Count {len(kids)} >>".encode()
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(objects) + 1)
    out += b"startxref\n%d\n%%%%EOF\n" % start
    return bytes(out)


class Reader:
    """Statt der Texterkennung: merkt sich jede Datei und liefert den Text aus ihrem Inhalt."""

    def __init__(self) -> None:
        self.files: list[tuple[str, bytes]] = []
        self.paths: list[Path] = []

    def __call__(self, way: ocr.Way, path: Path) -> Recognized:
        assert way is WAY
        data = path.read_bytes()
        self.files.append((path.suffix, data))
        self.paths.append(path)
        if b"KAPUTT" in data:
            return Recognized("", "Texterkennung fehlgeschlagen (Code 3)")
        text = data.partition(b"TEXT:")[2].partition(b";")[0].decode()
        return Recognized(text, "" if text else "kein Text erkannt")


def read(tmp_path: Path, data: bytes, reader: Reader | None = None, **more: object) -> scan.Scanned:
    path = tmp_path / "scan.pdf"
    path.write_bytes(data)
    return scan.read_pdf(WAY, path, read=reader or Reader(), **more)  # type: ignore[arg-type]


# --- Welche Seite gescannt ist -------------------------------------------------------------------


def test_a_page_counts_as_scanned_with_little_text_and_a_picture_all_over(tmp_path: Path) -> None:
    logo = (120.0, 0.0, 0.0, 60.0, 450.0, 700.0)
    almost = (612.0, 0.0, 0.0, 792.0 * (scan.SCAN_COVERAGE - 0.01), 0.0, 0.0)
    result = read(
        tmp_path,
        build(
            Page("Betriebshandbuch Abschnitt 1, Seite mit Text und Logo", [gray()], [logo]),
            Page("Seite 2", [gray(b"TEXT:Wartungsfenster;")]),
            Page("Zwanzig Zeichen Text, dahinter ein Bild", [gray(b"TEXT:nie gelesen;")]),
            Page("", [gray(b"TEXT:zu klein;")], [almost]),
            Page(""),
        ),
    )
    assert (result.pages, result.scanned, result.recognized, result.note) == (5, 1, 1, "")
    assert result.text.split(PAGE_BREAK) == [
        "Betriebshandbuch Abschnitt 1, Seite mit Text und Logo",
        "Wartungsfenster",
        "Zwanzig Zeichen Text, dahinter ein Bild",
        "",
        "",
    ]


def test_a_mixed_pdf_keeps_its_text_and_gains_the_scanned_pages(tmp_path: Path) -> None:
    reader = Reader()
    result = read(
        tmp_path,
        build(
            Page("Deckblatt mit echtem Text aus der Textebene"),
            Page("", [gray(b"TEXT:Anlage eins;")]),
            Page("", [jpeg(b"TEXT:Anlage zwei;")]),
        ),
        reader,
    )
    assert result.text == PAGE_BREAK.join(
        ["Deckblatt mit echtem Text aus der Textebene", "Anlage eins", "Anlage zwei"]
    )
    assert (result.pages, result.scanned, result.recognized) == (3, 2, 2)
    assert [suffix for suffix, _data in reader.files] == [".pgm", ".jpg"]
    # Die Dateien für die Erkennung sind danach weg, samt ihrem Ordner.
    assert not any(path.exists() or path.parent.exists() for path in reader.paths)


def test_strips_are_read_in_the_order_they_are_drawn(tmp_path: Path) -> None:
    quarter = 792.0 / 4
    strips = [(612.0, 0.0, 0.0, quarter, 0.0, 792.0 - quarter * (row + 1)) for row in range(4)]
    parts = [gray(b"TEXT:Zeile %d;" % row) for row in range(4)]
    result = read(tmp_path, build(Page("", parts, strips)))
    assert result.text == "Zeile 0\nZeile 1\nZeile 2\nZeile 3"
    assert (result.scanned, result.recognized) == (1, 1)


# --- Bildformate ---------------------------------------------------------------------------------


def test_pictures_come_out_as_files_the_recognition_can_open(tmp_path: Path) -> None:
    rgb = image(
        zlib.compress(b"".join(bytes((1, value % 251, 2)) for value in range(SIDE * SIDE))),
        "/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode",
    )
    bits = image(
        zlib.compress(b"\xf0" * (SIDE // 8 * SIDE)),
        "/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /FlateDecode",
    )
    plain = image(pixels(b"TEXT:ohne Filter;"), "/ColorSpace [/CalGray << >>] /BitsPerComponent 8")
    fax = image(
        b"\x00\x10\x01",
        "/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /CCITTFaxDecode"
        f" /DecodeParms << /K -1 /Columns {SIDE} /Rows {SIDE} >>",
    )
    jp2 = image(
        b"\x00\x00\x00\x0cjP  \r\n\x87\n\x00\x00\x00\x16ihdr"
        + SIDE.to_bytes(4) * 2
        + b"\x00\x01\x07\x07\x00\x00",
        "/Filter /JPXDecode",
    )
    reader = Reader()
    result = read(
        tmp_path,
        build(*(Page("", [item]) for item in (gray(b"TEXT:Grau;"), rgb, bits, plain, fax, jp2))),
        reader,
    )
    assert result.scanned == 6
    by_page = dict(enumerate(reader.files, 1))
    head = b"P5\n%d %d\n255\n" % (SIDE, SIDE)
    assert by_page[1] == (".pgm", head + pixels(b"TEXT:Grau;"))
    # RGB: der grüne Kanal als Grauwert.
    assert by_page[2] == (".pgm", head + bytes(value % 251 for value in range(SIDE * SIDE)))
    # Ein Bit je Punkt: Im PDF ist 0 Schwarz, im PBM 1.
    assert by_page[3] == (".pbm", b"P4\n%d %d\n" % (SIDE, SIDE) + b"\x0f" * (SIDE // 8 * SIDE))
    assert by_page[4] == (".pgm", head + pixels(b"TEXT:ohne Filter;"))
    assert by_page[5][0] == ".tif"
    assert by_page[5][1][:4] == b"II*\x00"
    assert by_page[6][0] == ".jp2"
    assert result.text.split(PAGE_BREAK)[0] == "Grau"


def test_special_forms_stay_unread_and_are_named(tmp_path: Path) -> None:
    palette = image(
        zlib.compress(bytes(SIDE * SIDE)),
        "/ColorSpace [/Indexed /DeviceRGB 1 <000000ffffff>] /BitsPerComponent 8"
        " /Filter /FlateDecode",
    )
    cmyk = image(
        zlib.compress(bytes(SIDE * SIDE * 4)),
        "/ColorSpace /DeviceCMYK /BitsPerComponent 8 /Filter /FlateDecode",
    )
    mask = image(zlib.compress(bytes(SIDE // 8 * SIDE)), "/ImageMask true /Filter /FlateDecode")
    jbig2 = image(b"\x00", "/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /JBIG2Decode")
    short = image(
        zlib.compress(bytes(7)), "/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode"
    )
    broken = image(b"kein zlib", "/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode")
    turned = (0.0, 792.0, -612.0, 0.0, 612.0, 0.0)
    reader = Reader()
    result = read(
        tmp_path,
        build(
            Page("", [jbig2]),
            Page("", [palette]),
            Page("", [cmyk]),
            Page("", [mask]),
            Page("", [short]),
            Page("", [broken]),
            Page("", [gray(b"TEXT:quer;")], rotate=90),
            Page("", [gray(b"TEXT:quer;")], [turned]),
            Page("", [gray()] * 9, [(612.0, 0.0, 0.0, 88.0, 0.0, 88.0 * row) for row in range(9)]),
            Page("", [gray(b"KAPUTT")]),
            Page("", [gray(b"leer")]),
        ),
        reader,
    )
    assert (result.pages, result.scanned, result.recognized, result.text.strip("\f")) == (
        11,
        11,
        0,
        "",
    )
    assert result.note == (
        "Seite 1 (Bildformat JBIG2), Seite 2 (Bild mit Farbpalette),"
        " Seiten 3 bis 4 (Bildformat wird nicht gelesen), Seiten 5 bis 6 (Bild nicht lesbar),"
        " 5 weitere aus anderen Gründen"
    )
    # Nur die beiden letzten Seiten kamen überhaupt bei der Erkennung an.
    assert len(reader.files) == 2
    assert scan.describe_gaps({"Seite gedreht": [7, 8], scan.REASON_PARTS: [9]}) == (
        "Seiten 7 bis 8 (Seite gedreht), Seite 9 (mehr als 8 Bilder auf der Seite)"
    )
    assert scan.describe_gaps({"Texterkennung fehlgeschlagen: Code 3": [1, 3, 4, 5, 9]}) == (
        "Seiten 1, 3 bis 5, 9 (Texterkennung fehlgeschlagen: Code 3)"
    )


def test_a_problem_of_the_recognition_is_named_without_brackets(tmp_path: Path) -> None:
    result = read(tmp_path, build(Page("", [gray(b"KAPUTT")]), Page("", [gray(b"nichts")])))
    assert result.note == (
        "Seite 1 (Texterkennung fehlgeschlagen: Code 3), Seite 2 (kein Text erkannt)"
    )


# --- Grenzen -------------------------------------------------------------------------------------


def test_a_picture_that_is_too_large_is_not_unpacked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    side = 5001
    assert side * side > scan.MAX_PAGE_PIXELS
    # Die Maße im PDF: Der Strom wird gar nicht erst entpackt (er wäre kaputt).
    declared = image(
        b"kein zlib",
        "/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode",
        side,
        side,
    )
    # Ein JPEG, dessen eigene Maße größer sind als die im PDF genannten.
    lying = jpeg(b"TEXT:nie gelesen;", side, side).replace(
        f"/Width {side} /Height {side}".encode(), f"/Width {SIDE} /Height {SIDE}".encode()
    )
    reader = Reader()
    result = read(tmp_path, build(Page("", [declared]), Page("", [lying])), reader)
    assert result.note == "Seiten 1 bis 2 (Seitenbild größer als 25 Millionen Bildpunkte)"
    assert reader.files == []
    # Eine Datei, die für die Erkennung zu groß ist, nennt ``ocr.recognize`` selbst.
    monkeypatch.setattr(ocr, "MAX_IMAGE_BYTES", 100)
    path = tmp_path / "gross.pdf"
    path.write_bytes(build(Page("", [gray(b"TEXT:zu gross;")])))
    assert scan.read_pdf(WAY, path).note == "Seite 1 (größer als 0 MiB)"


def test_pages_beyond_the_limit_stay_unread_and_are_named(tmp_path: Path) -> None:
    pages = [Page("", [gray(b"TEXT:Seite %d;" % number)]) for number in range(1, 6)]
    reader = Reader()
    result = read(
        tmp_path, build(*pages, Page("Schlussblatt mit echtem Text am Ende")), reader, budget=2
    )
    assert (result.pages, result.scanned, result.recognized) == (6, 5, 2)
    assert result.note == "Seiten 3 bis 5 (mehr als 50 gescannte Seiten)"
    assert len(reader.files) == 2
    assert result.text.split(PAGE_BREAK) == [
        "Seite 1",
        "Seite 2",
        "",
        "",
        "",
        "Schlussblatt mit echtem Text am Ende",
    ]
    assert scan.MAX_SCAN_PAGES == 50


def test_after_the_time_limit_no_further_page_is_started(tmp_path: Path) -> None:
    ticks = iter([0.0, 1.0, float(scan.MAX_SCAN_SECONDS), float(scan.MAX_SCAN_SECONDS) + 1])
    pages = [Page("", [gray(b"TEXT:Seite %d;" % number)]) for number in range(1, 4)]
    reader = Reader()
    result = read(tmp_path, build(*pages), reader, clock=lambda: next(ticks))
    assert result.recognized == 1
    assert result.note == "Seiten 2 bis 3 (Zeitgrenze von 10 Minuten erreicht)"
    assert len(reader.files) == 1


def test_a_file_that_is_no_pdf_raises_and_leaves_nothing_behind(tmp_path: Path) -> None:
    path = tmp_path / "kaputt.pdf"
    path.write_bytes(b"%PDF-1.4 Beispiel")
    with pytest.raises(PyPdfError):
        scan.read_pdf(WAY, path, read=Reader())


# --- Prüfung „maschinenlesbar“ -------------------------------------------------------------------


def test_recognized_text_is_a_hint_and_an_unread_scan_stays_unreadable() -> None:
    todo = "das PDF mit Textebene neu erzeugen oder den Inhalt als Markdown ablegen."
    whole = scan.Scanned(PAGE_BREAK.join(["Anlage eins", "Anlage zwei"]), 2, 2, 2)
    found, facts = scan.judged(scan.as_extracted(whole), rd.Facts(), scan.scan_state(whole))
    assert found == Extracted(SOURCE_SCAN, "Anlage eins Anlage zwei", pages=2)
    findings = rd.content_findings(found, facts)
    # Ein Befund, und nicht zusätzlich „kaum Text“ aus demselben Grund.
    assert findings == (rd.Finding(rd.SCAN, (2, 2, 2, "")),)
    rating = rd.rate(findings, "Wartungsvertrag 2026")
    assert rating.level == rd.LEVEL_HINTS
    assert rating.reasons == (
        "Der Text von 2 von 2 Seiten stammt aus der Texterkennung und kann Fehler enthalten:"
        f" {todo}",
    )
    assert rd.load(rd.dump(findings)) == findings

    part = scan.Scanned("Anlage eins\f\f", 3, 3, 1, "Seiten 2 bis 3 (Bildformat JBIG2)")
    found, facts = scan.judged(scan.as_extracted(part), rd.Facts(), scan.scan_state(part))
    assert rd.rate(rd.content_findings(found, facts), "Wartungsvertrag").reasons == (
        "Der Text von 1 von 3 Seiten stammt aus der Texterkennung und kann Fehler enthalten,"
        f" nicht erkannt: Seiten 2 bis 3 (Bildformat JBIG2): {todo}",
    )

    cover = "Deckblatt mit echtem Text aus der Textebene"
    kept = scan.Scanned(cover + "\f", 2, 1, 0, "Seite 2 (Bild mit Farbpalette)")
    found, facts = scan.judged(scan.as_extracted(kept), rd.Facts(), scan.scan_state(kept))
    assert (found.source, found.text, found.problem) == (SOURCE_PDF, cover, "")
    rating = rd.rate(rd.content_findings(found, facts), "Wartungsvertrag")
    assert rating.level == rd.LEVEL_HINTS
    assert rating.reasons == (
        f"1 von 2 Seiten gescannt und nicht erkannt, Seite 2 (Bild mit Farbpalette): {todo}",
    )

    lost = scan.Scanned("", 1, 1, 0, "Seite 1 (Bildformat JBIG2)")
    found, facts = scan.judged(scan.as_extracted(lost), rd.Facts(), scan.scan_state(lost))
    assert found.problem == "gescannt und nicht erkannt, Seite 1 (Bildformat JBIG2)"
    rating = rd.rate(rd.content_findings(found, facts), "Wartungsvertrag")
    assert rating.level == rd.LEVEL_UNREADABLE
    assert rating.reasons == (
        "Kein Text zu gewinnen, gescannt und nicht erkannt, Seite 1 (Bildformat JBIG2):"
        " das PDF mit Texterkennung neu erzeugen oder den Inhalt als Markdown ablegen.",
    )


def test_without_scanned_pages_nothing_changes() -> None:
    found = Extracted(SOURCE_PDF, "Serverraum 2", pages=1)
    facts = rd.Facts(pages=1)
    assert scan.judged(found, facts, None) == (found, facts)
    assert scan.judged(found, facts, ScanState(1, 0, 0, "")) == (found, facts)
    assert [item.code for item in rd.content_findings(found, facts)] == [rd.SPARSE]


# --- Stündlicher Lauf, Ablage und Seiten ---------------------------------------------------------


@pytest.fixture
def program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Tesseract als kleines Skript; liefert sein Protokoll (eine Zeile je gelesener Datei)."""
    script = tmp_path / "tesseract_ersatz.py"
    script.write_text(FAKE, encoding="utf-8")
    engine = Engine((sys.executable, str(script)))
    monkeypatch.setattr(docs_app, "SYNC_SECONDS", 0.0)
    monkeypatch.setattr(docs_app, "find", lambda _path, _languages: engine)
    monkeypatch.setattr(ocr, "load_library", lambda: None)
    monkeypatch.delenv("TESSDATA_PREFIX", raising=False)
    return Path(str(script) + ".log")


def calls(log: Path) -> int:
    """Wie oft das Ersatzprogramm das Bild einer PDF-Seite bekam (Fotos zählen nicht)."""
    lines = log.read_text().splitlines() if log.exists() else []
    return sum(line != "png" for line in lines)


def put(w: World, name: str, *pages: Page) -> None:
    (w.root / "Betrieb" / name).write_bytes(build(*pages))


def jobs(w: World, tmp_path: Path) -> Any:
    settings = load_settings({**base_env(tmp_path), "DOCS_ROOT": str(w.root)})
    return docs_app.create_app(settings, w.database, server_products=lambda: []).state


def stored(w: World, name: str) -> tuple[str, str, str]:
    with w.database.connect() as conn:
        row = conn.execute(
            "SELECT t.source, t.text, t.problem FROM doc_texts t JOIN docs d ON d.id = t.doc_id"
            " WHERE d.path = ?",
            (f"Betrieb/{name}",),
        ).fetchone()
    return row["source"], row["text"], row["problem"]


def test_the_hourly_run_reads_scanned_pdfs_for_search_view_and_care_list(
    world: tuple[TestClient, World], tmp_path: Path, program: Path
) -> None:
    client, w = world
    put(
        w,
        "Wartungsvertrag.pdf",
        Page("", [gray(b"TEXT:Wartungsfenster Dienstag;")]),
        Page("", [jpeg(b"TEXT:Seriennummer SN-48213;")]),
    )
    put(w, "Altbestand.pdf", Page("", [image(b"\x00", "/Filter /JBIG2Decode")]))
    as_user(client, "anna")
    view = "/docs/view/Betrieb/Wartungsvertrag.pdf?ansicht=text"
    # Eine Seite liest den Text der Textebene nach, erkennt aber nichts.
    before = client.get(view).text
    assert "Kein Text zu gewinnen: kein Text (vermutlich gescannt)." in before
    assert "doc-scan-note" not in before
    assert calls(program) == 0
    assert (
        "Wartungsvertrag.pdf</a>" not in client.get("/docs/search", params={"q": "sn-48213"}).text
    )

    state = jobs(w, tmp_path)
    state.review_job()
    assert calls(program) == 2
    assert stored(w, "Wartungsvertrag.pdf") == (
        SOURCE_SCAN,
        "Wartungsfenster Dienstag Seriennummer SN-48213",
        "",
    )
    assert stored(w, "Altbestand.pdf") == (
        SOURCE_PDF,
        "",
        "gescannt und nicht erkannt, Seite 1 (Bildformat JBIG2)",
    )
    # Suche
    assert "Wartungsvertrag.pdf</a>" in client.get("/docs/search", params={"q": "sn-48213"}).text
    # Textansicht: der Text, und dass er erkannt ist
    page = client.get(view).text
    assert "Wartungsfenster Dienstag Seriennummer SN-48213" in page
    assert (
        "<strong>Texterkennung:</strong> Der Text von 2 von 2 Seiten stammt aus der"
        " Texterkennung auf diesem Server. Die Erkennung macht Fehler: vor dem Verwenden mit"
        " dem PDF vergleichen.</p>"
    ) in page
    other = client.get("/docs/view/Betrieb/Altbestand.pdf?ansicht=text").text
    assert "Kein Text zu gewinnen: gescannt und nicht erkannt, Seite 1 (Bildformat JBIG2)." in other
    assert "doc-scan-note" not in other
    # Pflegeliste: erkannt ist ein Hinweis, unerkannt bleibt „nicht lesbar“
    care = panel(client.get("/docs/care").text, "maschinenlesbar")
    row = care.partition("Wartungsvertrag.pdf</a>")[2].partition("</tr>")[0]
    assert "mit Hinweisen" in row
    assert "Der Text von 2 von 2 Seiten stammt aus der Texterkennung" in row
    row = care.partition("Altbestand.pdf</a>")[2].partition("</tr>")[0]
    assert "nicht lesbar" in row
    assert "gescannt und nicht erkannt, Seite 1 (Bildformat JBIG2)" in row
    assert care.count("Wartungsvertrag.pdf</a>") == care.count("Altbestand.pdf</a>") == 1

    # Ohne Änderung der Datei wird nichts noch einmal erkannt.
    assert state.scan_job() == 0
    state.review_job()
    assert calls(program) == 2
    # Neue Regeln prüfen alles neu: Der erkannte Text bleibt, erkannt wird nichts.
    docs = DocRepository(w.database)
    assert docs.pending_scans(scan.SCAN_VERSION, 10) == []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(docs_app, "RULES_VERSION", rd.RULES_VERSION + 1)
        later = jobs(w, tmp_path)
        assert later.index(50) >= 2
        assert later.scan_job() == 0
    assert calls(program) == 2
    assert stored(w, "Wartungsvertrag.pdf")[:2] == (
        SOURCE_SCAN,
        "Wartungsfenster Dienstag Seriennummer SN-48213",
    )
    assert (
        stored(w, "Altbestand.pdf")[2] == "gescannt und nicht erkannt, Seite 1 (Bildformat JBIG2)"
    )
    with w.database.connect() as conn:
        found = conn.execute(
            "SELECT r.findings FROM doc_readability r JOIN docs d ON d.id = r.doc_id"
            " WHERE d.path = 'Betrieb/Wartungsvertrag.pdf'"
        ).fetchone()[0]
    assert rd.load(found) == (rd.Finding(rd.SCAN, (2, 2, 2, "")),)
    # Ein neuer Stand der Datei wird neu erkannt; ein neuer Stand des Lesers ebenfalls.
    put(w, "Wartungsvertrag.pdf", Page("", [gray(b"TEXT:Neuer Stand;")]))
    state.review_job()
    assert calls(program) == 3
    assert stored(w, "Wartungsvertrag.pdf")[1] == "Neuer Stand"
    assert len(docs.pending_scans(scan.SCAN_VERSION + 1, 10)) == 2


def test_a_mixed_pdf_is_complete_after_the_run(
    world: tuple[TestClient, World], tmp_path: Path, program: Path
) -> None:
    client, w = world
    put(
        w,
        "Angebot.pdf",
        Page("Angebot mit echtem Text aus der Textebene"),
        Page("", [gray(b"TEXT:Unterschrift Anlage;")]),
        Page("", [image(b"\x00", "/Filter /JBIG2Decode")]),
    )
    as_user(client, "anna")
    jobs(w, tmp_path).review_job()
    assert stored(w, "Angebot.pdf") == (
        SOURCE_SCAN,
        "Angebot mit echtem Text aus der Textebene Unterschrift Anlage",
        "",
    )
    page = client.get("/docs/view/Betrieb/Angebot.pdf?ansicht=text").text
    assert "Der Text von 1 von 3 Seiten stammt aus der Texterkennung auf diesem Server." in page
    assert "Nicht erkannt: Seite 3 (Bildformat JBIG2).</p>" in page


def test_without_recognition_nothing_changes(
    world: tuple[TestClient, World], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, w = world
    monkeypatch.setattr(docs_app, "SYNC_SECONDS", 0.0)
    monkeypatch.setattr(docs_app, "find", lambda _path, _languages: None)
    put(w, "Wartungsvertrag.pdf", Page("", [gray(b"TEXT:Wartungsfenster;")]))
    as_user(client, "anna")
    state = jobs(w, tmp_path)
    state.review_job()
    assert state.scan_job() == 0
    assert stored(w, "Wartungsvertrag.pdf") == (SOURCE_PDF, "", "kein Text (vermutlich gescannt)")
    with w.database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM doc_scans").fetchone()[0] == 0
    care = panel(client.get("/docs/care").text, "maschinenlesbar")
    assert "Kein Text zu gewinnen, vermutlich gescannt:" in care
    search = client.get("/docs/search", params={"q": "wartung"}).text
    assert "ein gescanntes PDF hat keine und ist nur über Name und Schlagwort zu finden" in search


def test_one_pdf_cannot_stop_the_run_and_the_rest_follows_next_time(
    world: tuple[TestClient, World], tmp_path: Path, program: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, w = world
    put(w, "A.pdf", Page("", [gray(b"TEXT:erstes;")]))
    put(w, "B.pdf", Page("", [gray(b"TEXT:zweites;")]), Page("", [gray(b"TEXT:Blatt;")]))
    put(w, "C.pdf", Page("", [gray(b"TEXT:drittes;")]), Page("", [gray(b"x")]), Page("", [gray()]))
    as_user(client, "anna")
    real = scan.read_pdf
    seen: list[str] = []

    def failing(way: ocr.Way, path: Path) -> scan.Scanned:
        seen.append(path.name)
        if len(seen) == 1:
            raise RuntimeError("intern")
        return real(way, path)

    monkeypatch.setattr(docs_app, "read_pdf", failing)
    client.get("/docs/view/Betrieb/A.pdf")  # gleicht die Tabelle mit den Dateien ab
    state = jobs(w, tmp_path)
    state.index(50)
    # Die kleinste Datei zuerst: A scheitert, B wird gelesen, danach ist die Grenze erreicht.
    assert state.scan_job(2) == 2
    assert seen == ["A.pdf", "B.pdf"]
    assert stored(w, "A.pdf") == (SOURCE_PDF, "", "kein Text (vermutlich gescannt)")
    assert stored(w, "B.pdf")[:2] == (SOURCE_SCAN, "zweites Blatt")
    assert state.scan_job(2) == 1
    assert seen == ["A.pdf", "B.pdf", "C.pdf"]
    assert stored(w, "C.pdf")[:2] == (SOURCE_SCAN, "drittes")
    # Das gescheiterte PDF wird nicht jede Stunde neu versucht.
    assert state.scan_job() == 0


def test_migration_136_adds_an_empty_table(world: tuple[TestClient, World]) -> None:
    _client, w = world
    assert latest_schema_version() >= 136
    with w.database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM doc_scans").fetchone()[0] == 0


# --- Echte Erkennung -----------------------------------------------------------------------------


def png_parts(data: bytes) -> tuple[int, int, bytes]:
    """Breite, Höhe und der gepackte Inhalt (alle ``IDAT``) eines PNG in Grau mit 8 Bit."""
    at, packed, width, height = 8, b"", 0, 0
    while at < len(data):
        size = int.from_bytes(data[at : at + 4])
        kind, body = data[at + 4 : at + 8], data[at + 8 : at + 8 + size]
        if kind == b"IHDR":
            width, height = int.from_bytes(body[:4]), int.from_bytes(body[4:8])
            assert body[8:10] == b"\x08\x00"
        elif kind == b"IDAT":
            packed += body
        at += size + 12
    return width, height, packed


def test_the_real_library_reads_scanned_pages(tmp_path: Path) -> None:
    """Liest Seiten, deren Bild den Text aus ``daten/texterkennung.png`` zeigt: als Grau, RGB
    und mit einem Bit je Punkt. Nur mit tesserocr und deutschen Sprachdaten."""
    if REAL_LIBRARY() is None:
        pytest.skip("tesserocr ist nicht installiert")
    library = ocr.find_library("deu")
    if library is None:
        pytest.skip("deu.traineddata fehlt (Ordner tessdata neben tesserocr oder TESSDATA_PREFIX)")
    width, height, packed = png_parts(PICTURE.read_bytes())
    # Der Inhalt eines PNG ist Flate mit dem Vorfilter 15: Das PDF nimmt ihn, wie er ist.
    predicted = (
        "/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode"
        f" /DecodeParms << /Predictor 15 /Colors 1 /BitsPerComponent 8 /Columns {width} >>"
    )
    first = tmp_path / "grau.pdf"
    first.write_bytes(build(Page("", [image(packed, predicted, width, height)])))
    page = PdfReader(str(first)).pages[0]
    raw = bytes(page["/Resources"]["/XObject"]["/Im0"].get_data())  # type: ignore[index]
    assert len(raw) == width * height
    rgb = image(
        zlib.compress(b"".join(bytes((value, value, value)) for value in raw)),
        "/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode",
        width,
        height,
    )
    assert width % 8 == 0
    packed_bits = bytes(
        sum((raw[at + bit] > 127) << (7 - bit) for bit in range(8)) for at in range(0, len(raw), 8)
    )
    bits = image(
        zlib.compress(packed_bits),
        "/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /FlateDecode",
        width,
        height,
    )
    path = tmp_path / "scan.pdf"
    path.write_bytes(
        build(
            Page("", [image(packed, predicted, width, height)]),
            Page("", [rgb]),
            Page("", [bits]),
            Page("Eine Seite mit echtem Text aus der Textebene"),
        )
    )
    result = scan.read_pdf(library, path)
    assert (result.pages, result.scanned, result.recognized, result.note) == (4, 3, 3, "")
    expected = [
        "Schaltschrank Keller",
        "Seriennummer SN-48213",
        "Gerät: USV, Größe 2",
        "Prüfung fällig im März",
    ]
    pages = result.text.split(PAGE_BREAK)
    assert [page.split("\n") for page in pages[:2]] == [expected] * 2
    # Hart auf Schwarzweiß gestellt liest Tesseract die kleine Schrift je nach Sprachdaten
    # mit einem Fehler in der Nummer: Hier zählt, dass es die Datei öffnet und liest.
    bitonal = pages[2].split("\n")
    assert (bitonal[0], bitonal[2:]) == (expected[0], expected[2:])
    assert bitonal[1].startswith("Seriennummer SN-48")
    assert pages[3] == "Eine Seite mit echtem Text aus der Textebene"
